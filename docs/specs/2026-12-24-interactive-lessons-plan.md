---
title: Interactive Lessons Plan
doc_type: plan
status: active
date: 2026-12-24
---

# Interactive Lessons Plan

Goal: a second product beside the podcast. You ask a question, such as "Why doesn't the moon fall down?", and get a
lesson of 5 to 10 minutes: a guide's voice, a moving picture you can touch, training, and an agent that answers your
why-questions. Scope: the lesson format, its player, the live agent, the run that makes a lesson, its automatic checks
and its place in the Studio. Series, scripts and recordings stay as they are.

Written for the operator and the agents who implement it. References to the code were checked against `e49d471` on
24 December 2026. Rules that already hold are owned by the docs this plan links to.

## Status

**[Step 1](#11-steps), the lab, has begun. The operator rejected three versions of the orbit lesson on 24 December 2026,
then agreed to a new explanation as text and asked for a schematic picture and a voice that does not sound cut together.
They found the fourth version, which follows both, good enough, about 6 of 10. The Saalfeld lesson was built on
25 December 2026 from an explanation they had agreed to as text; their verdict is open. What each version taught is in
the [lab README](../../evals/lesson_lab/README.md). Nothing in the product is implemented.**

The operator decided on 24 December 2026 (why: D-TODO(interactive-lessons)):

1. **On top of the podcasts.** Lessons support a series or stand alone. They are for the moment something new has to be
   understood.
2. **One question makes one lesson.** A topic grows as a map of the questions asked.
3. **Two speeds.** What can be tested against established results is built quickly, without a research run. Everything
   else rests on real research and takes longer.
4. **A film you can touch.** It runs on its own, stops at two or three moments for a guess, and can be grabbed at any
   time. There are no points and no "wrong".
5. **Made for someone, open to everyone.** The operator says for whom a lesson is when creating it. Anyone can use it;
   only the operator creates one.
6. **A live agent answers why-questions in every lesson,** without restriction.
7. **Understood means:** the training is solved and no question is left. The main test is explaining the idea in one's
   own words.
8. **Nothing about a learner is stored.**
9. **Automatic checks decide.** The operator does not approve a lesson. One that fails its checks is not shown, and
   whatever is uncertain looks uncertain.
10. **History is shown:** maps, drawings, movement, power and influence, hierarchies, networks.
11. **Quota:** lessons use the same subscriptions as the podcasts. When the quota is used up, work goes on after the
    reset. The format is revised until it is good, not until a budget ends.

[PRODUCT › Out of scope](../PRODUCT.md#out-of-scope) lists learning features as outside the MVP. That entry changes when
the first lesson can be made in the Studio (step 5).

## 1. What a lesson is

### 1.1 The idea

A podcast script puts everything into words, so a picture added later only decorates it. In a lesson, voice and picture
are written together: the voice says what the eye cannot see, and the picture shows what the voice would struggle to
describe.

- **One thing to play with** stays on the screen for the whole lesson and grows with it.
- **One idea** is what should click, written as one sentence: "The moon is what did not fall back down."
- **Text** on the screen is limited to labels, short code and source passages. A formula comes last, as a name for what
  was just seen. Subtitles are off until someone turns them on.
- **One guide** speaks to the learner. A second voice appears only where two views clash.

### 1.2 What there is to play with

| Kind | For | What you do | What makes it true |
| --- | --- | --- | --- |
| Rule | Physics, chemistry, mathematics | Change it, predict, compare | It agrees with established results |
| Process | Programming, algorithms, how a language model works | Step through it, break it, fix it | It does what the real process does, step by step |
| World | History, geography | Move through time, follow people and power, decide with what someone knew then | Every place, date and relation has a source |
| System | Agents, knowledge platforms, organisations | Add, remove or contradict something and watch the effect | Its rules are stated, and real cases back them |

A lesson has one main kind and may borrow from another.

### 1.3 How a lesson runs

| Part | What happens | In the orbit lesson |
| --- | --- | --- |
| Opening | A question and the thing itself, within the first 20 seconds | The moon hangs above you, the earth pulls at it as it pulls at you. Time runs back 4.5 billion years. |
| Building up | Speech and picture in short steps; one new thing per step | You steer another body into the young earth: a direct hit leaves no moon, a glancing one leaves debris. |
| Guess (2 or 3 times) | The lesson stops and waits. The guess plays out as the learner made it. | You throw a piece yourself, until one has fallen back, one has left and one has stayed. |
| The click | The idea becomes visible, then it is said | All the debris flies at once; what stays gathers into the moon. |
| Training | Do it, transfer it, explain it ([1.4](#14-training)) | Turn the earth until today while the moon moves away; say what becomes of Mars's moon Phobos; then answer a friend. |
| End | No question is left | "Any more whys?" |

**The explanation comes first.** Before anything is drawn or recorded, it is written as a few lines of plain text: one
idea, found by something the learner does, not announced by the guide. If the text alone does not click, no picture will
save it. In the lab the operator reads it, after three simulated learners; in a finished run the simulated learner does
([7.4](#74-it-teaches)).

The parts are an order, not a rhythm. The content decides how long each one is and where the lesson stops, as for the
podcast's breathers ([Listenability](../TEACHING.md#listenability)).

### 1.4 Training

1. **Do it:** reach a goal in the scene.
2. **Transfer it:** the same idea in a situation the lesson has not shown. A rule or a process gives new variants
   without end. A world asks instead to order events, to follow the power, or to say who depends on whom.
3. **Explain it:** the learner explains the idea in their own words, and the live agent responds
   ([5.2](#52-explain-it)).

A mistake leads back to the step where that part of the idea appeared, never to a mark. Multiple choice is not used: it
mostly tests recognition and guessing.

## 2. What exists and what is missing

| Needed | Today | Consequence |
| --- | --- | --- |
| Researched, source-bound content | Research runs, evidence checks, supplementary research ([RESEARCH](../RESEARCH.md)) | Used as they are |
| An agent that drafts, checks and revises | The story agent's session with its command scripts (`story_agent.run_agent`, [Story agent](../SCRIPTS.md#story-agent)) | The lesson agent works the same way |
| Runs, resume, quota pauses, money limits | `runner.execute_stages`, `provider_pool.AdapterPool`, [Budgets](../BUSINESS_LOGIC.md#budgets) | A new run kind `lesson` |
| Speech in time with the picture | ElevenLabs returns the start and end of every turn, and the take's record keeps them (`voice_segments`). `timeline.json` has one row per passage only. | Each step is spoken in one go, and the picture follows cues inside it. In the lab a speech recogniser finds out when each word is spoken |
| Data a picture can show | A finding is a prose statement with evidence (`research_models.Finding`) | Facts for the picture need fields of their own ([6.3](#63-facts-for-the-picture)) |
| A model that sees the picture | No adapter passes an image. A Claude Code session can read image files. | Checks that look at screenshots run as sessions, not as structured calls |
| Running model-written code safely | The Studio's page allows only its own scripts and holds the token for every change | Lessons get a server and a page of their own ([4.2](#42-safety)) |
| A tablet for everyone | `--lan` gives any device in the home network full control of the Studio ([Studio access](../SECURITY.md#studio-access)) | The lesson server serves lessons and nothing else |

## 3. The lesson format

A lesson is a folder: `lesson.json`, the scene's code and drawings, the audio clips and the sources. `lesson.json` is a
versioned contract. These are its parts; the lab settles the exact fields.

| Part | Holds |
| --- | --- |
| `question`, `idea`, `audience`, `language`, `kind`, `lane` | What the lesson answers, the sentence that should click, for whom, and how it was made |
| `scene` | The code module, its start state, the **controls** (what a learner can grab, with ranges) and the **actions** (what narration and agent may do, with parameters) |
| `steps` | In order: the narration with its cues, its clip, the actions that start with it, whether the lesson runs on or waits, and what comes next |
| `guesses` | What is asked, how the learner answers in the scene, and a reaction for each kind of answer |
| `tasks` | Start state, goal as a condition on the scene's state, and the step a mistake leads back to |
| `explanation` | The points a good explanation needs, and a model explanation with its clip |
| `misconceptions` | What people often believe, and the scene state that shows where the belief breaks |
| `answers` | Prepared answers to the likely why-questions, each with a clip and actions |
| `provenance` | For every visible element: `sourced`, `reconstructed` or `imagined`, with its references |
| `tests` | The established results the scene must reproduce ([7.2](#72-truth-in-a-quick-lesson)) |

**The scene contract.** The scene draws and simulates; the player leads. A scene can set, return and restore its state,
run a named action, move forward by a given amount of time and report when it is touched. It has no clock, no sound, no
randomness without a given seed and no network access. The player can therefore pause it at any point, and the checks
can run it without waiting.

**After a grab** the narration pauses. When the learner lets go, "Continue" („Weiter“) restores the state the step
expects.

## 4. Player and safety

### 4.1 The player

The player is fixed, tested code in the package, written like the Studio's page without a build step. It owns the audio,
the steps, waiting, training, questions, subtitles, sources and the look. The lesson agent writes only the scene and the
content. This is the middle way between fixed templates, which would soon look alike, and free pages, which would each
break in their own way.

- **Touch first:** a tablet held sideways is the reference size. Mouse, keyboard and an upright phone work too.
- **Sound** starts with the first tap, as browsers require.
- **Uncertain things look uncertain:** the player offers one set of marks for reconstructed and imagined elements
  (faded, dashed, labelled), and every element's source is one tap away.
- **Accessibility:** subtitles, reduced motion, keyboard operation, and never colour alone as a carrier of meaning.

### 4.2 Safety

The scene's code is written by a model, so it is treated as untrusted:

- **A server of its own.** The process of `pla studio` opens a second port for lessons (default 8770). It serves
  published lessons and takes questions to the live agent. It has no route to projects, runs, settings or keys, and it
  never hands out the Studio's token. `--lessons-lan` opens only this port to the home network.
- **A frame of its own.** The scene runs in a sandboxed frame without the page's origin. Its content policy allows only
  the lesson's own files and no connection anywhere. It talks to the player through messages, and the player checks each
  one against the contract.
- **Never outside a browser.** Neither Python nor Node executes a scene. The checks run it in a headless browser with
  the same policy, an empty profile and no network.

## 5. The live agent

### 5.1 Why-questions

The learner taps or writes a question at any time, and the lesson pauses. The agent gets the lesson, its cited source
passages, the current step, the scene's state and the conversation so far. It answers with a contract:

- a short spoken answer, usually two or three sentences;
- actions in the scene that show it, only those the scene declares and with values code has checked;
- what the answer rests on: the lesson, a source, or general knowledge. General knowledge is named as such.

It answers from the lesson and its sources first and says plainly when it does not know. A question that leads away
from the lesson's idea gets a short answer and the way back.

**Prepared answers.** While a lesson is made, an agent that has read it writes the why-questions a learner is likely to
ask, and their answers. They pass the same checks as the lesson. A question that fits one gets it at once and costs no
quota.

### 5.2 Explain it

> **Lesson:** Why doesn't the moon fall down?
> **Learner:** Because there is no gravity up there.
> **Agent:** Let's try that. *It switches gravity off, and the moon flies away in a straight line.* What was gravity
> doing?
> **Learner:** Pulling it back. But it runs so fast that it only gets around the corner?
> **Agent:** Exactly. So what would happen if it stood still?

- The agent compares the explanation with the lesson's `explanation` points and `misconceptions`, not with its own
  feeling. Its answer names the points it heard and the ones still missing.
- For a missing point or a misconception it shows what the learner's explanation would lead to, and asks again.
- The explanation counts when every required point is there, in any words. The learner can hear the model explanation at
  any time.

### 5.3 Nothing is stored

- Questions, answers, explanations and results live in the open page and are gone when it closes.
- A model call normally keeps its prompt and answer in the call folder
  ([Per-call records](../ARCHITECTURE.md#per-call-records)). A live call uses a temporary folder that is deleted when the
  call ends, on an error too. Only its time, model, tokens and cost remain.
- The log never holds a question or an answer. The provider receives them, as with every model call
  ([Trust boundaries](../SECURITY.md#trust-boundaries)); its own retention is not in our hands.

### 5.4 Quota and access

- Live calls follow the rule `auto` and go before waiting runs. When no quota is left, the prepared answers and the model
  explanation take over, and the page says when live answers return.
- **Terms of the account:** Anthropic's consumer terms require a user to be 18 or older; OpenAI's EU terms name 13 with a
  parent's permission (read on 24 December 2026; whether these cover Codex is not confirmed). The software sets no
  limit; whoever owns the account decides who uses it.

## 6. How a lesson is made

### 6.1 Two lanes

| | Quick | Researched |
| --- | --- | --- |
| For | Rules and processes with established results: school and basic university physics, chemistry, mathematics, algorithms | Worlds, systems, and everything recent or disputed |
| Rests on | General knowledge, tested against established results | A completed research run of the project; a small one is started if there is none |
| Truth check | [7.2](#72-truth-in-a-quick-lesson) | [7.3](#73-truth-in-a-researched-lesson) |

The first stage proposes the lane, and the operator can change it. A quick lesson for which no established results can be
named moves to the researched lane.

### 6.2 Where it lives

A lesson belongs to a project. An existing one, such as Orlagau, lends its research. A question of its own gets a new
project without a series. Lessons are kept in `projects/<project>/lessons/<lesson_id>/` and never touch `episodes/`, the
series plan or the episodes' exports. Their request (question, audience, lane) is stored there and not in
`project.yaml`, since a new field in the brief can change the hash that existing runs are bound to
([Runs, resume and input binding](../BUSINESS_LOGIC.md#runs-resume-and-input-binding)).

### 6.3 Facts for the picture

A researched lesson needs facts a picture can show. One call per lesson collects them from the cited sections, in the
way the story material is collected ([Story material](../TEACHING.md#story-material)):

- **events:** what, who, where, and the date as a range;
- **places:** the name as the source has it, today's name, coordinates, and how certain the identification is;
- **relations:** who stands to whom in which way, from when to when;
- **quantities:** value, unit and range.

Each carries its section and a verbatim anchor, and code drops one whose anchor does not hold. Coordinates come from an
open gazetteer, since sources rarely give them. Rivers, relief and coastlines come from open map data bundled with its
licence.

### 6.4 Stages of the run

New run kind `lesson`, command `pla lesson <project> --question "…" --for "…"`:

1. **`concept`:** the idea, kind, lane, misconceptions, explanation points and what there is to play with. A second call
   that does not see the scene writes the established results (quick) or collects the facts for the picture (researched).
2. **`build`:** the lesson agent's session (Opus 5.6). It plans, then writes `lesson.json` and the scene. Its commands:
   `check` (the code checks), `look` (screenshots of any step, which it then views), `critique` (the editor), and for
   researched lessons `search` and `read`.
3. **`review`:** the checks of [section 7](#7-automatic-checks), with repairs limited to what a point names.
4. **`voice`:** the clips, only after the review has passed. A step is one take and is never put together from pieces;
   the operator found the lab's third version, cut at every sentence and reaction, creepy. While the learner acts, the
   picture reacts and the voice is silent.
5. **`publish`:** a last check with the real clip lengths, then the finished folder.

## 7. Automatic checks

No person approves a lesson, so these checks are the only gate. A lesson that fails is not shown. The operator sees why
and can rebuild it with a note, change the question or delete it.

### 7.1 It works

Run by code in a headless browser: every file is there, every step can be reached, every guess and task can be answered,
every control goes to both ends without an error or an impossible number, the scene stays inside the screen in both
orientations and moves smoothly, and nothing asks for the network. A task must not be solved at its start, and random
taps must not solve it.

### 7.2 Truth in a quick lesson

- **Established results:** cases with the state, the expected result, the tolerance and where the result comes from,
  such as the speed of a circular orbit at a given height. They are written before the scene exists.
- **A second calculation:** an independent call writes the same rule as plain code. Both run in the browser over many
  random states and must agree.
- **What must always hold:** energy, mass, or an algorithm's correct output.

A simplification is allowed when the lesson says so once, where it matters.

### 7.3 Truth in a researched lesson

- Every spoken statement passes the script review's evidence rules
  ([Evidence review](../SCRIPTS.md#evidence-review)).
- Every visible element has a `provenance`. A `sourced` element needs a reference that says what the picture shows: a
  border line needs a source for the line, not only for the lordship.
- What the sources leave open stays visibly open. A lesson never invents what would have happened otherwise.

### 7.4 It teaches

- **The plain text first:** the simulated learner reads the explanation before a scene exists and says in their own words
  what they now understand, where it clicked, and what is only claimed. The scene is built only once that is the idea. In
  the lab three learners who differ (an impatient craftsman, a child, a physics teacher) stumbled over the same places.
  They also asked in every round where the moon's speed comes from; that was put aside as an extra, and the operator
  rejected the lesson for it. A question that keeps coming back belongs into the explanation. For Saalfeld two readers and
  a historian went over the text three times and once over the spoken words: what clicked was the learner's own promise,
  not the idea that explained everything, which the historian could refute.
- **What is really going on:** before the text is written, the cause, the history, both sides of every pull or influence,
  and what changes over time are listed. The lesson may leave some of it out, but shows nothing that contradicts it.
- **A simulated learner,** a session told for whom the lesson is, sees the screenshots and hears the words. It makes
  plausible wrong guesses, asks whys and explains the idea wrongly once for each misconception. The lesson must lead it
  back every time, and the live agent must not accept a wrong explanation.
- **Voice and picture fit:** no sentence speaks of something that is not on the screen, and none merely reads out what
  the eye already sees.
- **The editor** rates tension, clarity and play. The rating is set against the operator's own verdicts from the lab, as
  the narration judge was. Until then it only advises.

### 7.5 What the checks cannot do

The established results are strong evidence. For history and organisations a model compares a picture with sources, and
another model can miss the same mistake. This is the residual risk of having no approval. It is kept small by the marks
for uncertain elements, by sources one tap away and by "rebuild with a note".

Every review loop here follows the rules of the
[review-loop plan](2026-10-04-review-loop-decision-gates-plan.md): it remembers its earlier points, and a follow-up looks
only at what changed or is still open.

## 8. History in particular

History has no rule to simulate, so playing means changing one's view, not the past:

- **Time as the main control:** the map, the people and their ties change together.
- **Follow one thing:** a person, a family, a monastery or a piece of land.
- **Switch the lens** on the same moment: the map, the network of who depends on whom, the hierarchy.
- **Decide with what they knew:** the learner chooses with the knowledge of a person at that time, then sees what the
  charter records.
- **Compare with the usual map:** a filled coloured area beside what the sources carry.
- **Drawings** of places, clothing and objects are marked as `reconstructed` or `imagined`.

A lesson still needs a person or a case that carries it. Who researched what stays out of the narration and is found
behind the source tap.

## 9. In the Studio

- **A fourth place „Lernen“** (Learn) in a project, beside „Serie“, „Folgen“ and „Grundlagen“, and an entry on the
  overview for a question of its own.
- **Creating one:** the question, for whom, and optionally the project whose research it uses. The proposed lane is
  shown before the build starts.
- **The map:** a topic's lessons as connected questions. Why-questions that lead further than a lesson are offered as the
  next ones. The map shows lessons, never a person's progress.
- **The lesson page** (port 8770) shows the finished lessons and nothing else. It is the address for the tablet.
- **The microphone:** browsers allow it only on encrypted connections, which the home-network address is not. At first
  the tablet keyboard's own dictation serves for speaking.
- Text comes from both catalogs; a lesson is in the project's content language, German first.
- Lessons carry the same AI notice as the podcast's exports ([AI marking](../AUDIO.md#ai-marking)).

## 10. Quality and cost

- **The measure is the operator's verdict:** did it click? The lab's three lessons set the bar, and later ones are
  compared with them.
- **Cost is not known yet.** For comparison: a story agent's session, one podcast episode's writing, costs 23.1 USD at
  API prices (median). Every lab lesson records its tokens, cost and duration.
- **Speed is the main risk of the quick lane.** The story agent's measured sessions took 47 to 61 minutes, and ElevenLabs
  took about 90 seconds for a passage of 1,547 characters. A lesson has far fewer words but also code, checks and
  screenshots.

## 11. Steps

Each step ends with the operator's verdict before the next one begins.

1. **Lab** (`evals/lesson_lab`). Three lessons built by hand, each a kind of its own, with a first simple player and a
   live agent. Each begins as a plain-text explanation the operator has read, and is revised until they find it good:
   - "Why doesn't the moon fall down?" (rule, quick);
   - "Why did Saalfeld change hands so often?" (world, researched, from the finished Orlagau research, whose episode 8
     asks this);
   - "Why does an agent answer wrongly although the right document is there?" (system, researched).

   The orbit lesson comes first, since it settles how a lesson should feel. Saalfeld comes second, since it is the most
   likely to break the idea. The lab also measures what [section 13](#13-verification-list) names.
2. **Format and player.** The contract from what the three lessons share, the player, the lesson server and its safety.
   The three lab lessons play in it.
3. **Checks.** Everything in section 7. They must pass the three lab lessons and refuse copies with planted mistakes:
   wrong gravity, a border without a source, an unsolvable task, narration that does not match the picture.
4. **Lesson agent and run kind.** `pla lesson` makes the three lab questions again, compared with the lab's versions,
   then five new ones that include chemistry, mathematics and programming.
5. **Studio.** The place „Lernen“, progress, stop cards, the lesson page for the tablet, and the docs including PRODUCT's
   scope.
6. **Map and passing on.** The topic map, and a lesson as one file for others. Everything in it works except the live
   agent; prepared answers and the model explanation stand in.

## 12. Decisions

### Taken by default

The operator may change these.

| Question | Default | Why |
| --- | --- | --- |
| Agent's model | Opus 5.6; the reasoning level is set in the lab | It writes the podcast scripts; the level decides the speed |
| Drawing | Schematic, bright and carefully drawn by code, no photographs; one colour for each kind of thing throughout | The operator found the first flat sketch ugly and lazy, and the photographic film creepy. A drawing can be animated, tested and corrected, and needs no new provider |
| Other people | They run their own Studio with their own access | The project is an open-source tool without accounts or hosting |
| Voice | Recorded narration, never a browser's voice; local Qwen in the lab, later the workspace's speech provider with one voice chosen for lessons | The operator found the browser's voice bad; Qwen is free and local, but too slow for live answers (O-12) |

### Open

Also listed in [DECISIONS](../DECISIONS.md#open-questions).

| ID | Question | Recommendation |
| --- | --- | --- |
| O-11 | How long may a quick lesson take from the question to playing? | At most 30 minutes. Confirm or change it with the lab's figures. |
| O-12 | Are live answers spoken in the guide's voice even if that takes longer? | Yes if the voice starts within about 5 seconds; otherwise the scene moves first and the voice follows. |
| O-13 | May drawings come from an image model? | Not at first. Later only for elements marked as imagined. |
| O-14 | May learners write their own code in programming lessons? | Not at first: they change values and lines the lesson offers. |
| O-15 | May every device in the home network use live answers, and so your quota? | Yes, one question at a time per device, with a switch in the settings. |

## 13. Verification list

| ID | What to verify | How | Status |
| --- | --- | --- | --- |
| V-86 | Tokens, cost and duration of a lesson per stage | Lab records for all three lessons | open |
| V-87 | Time until a live answer begins, as movement and as voice, on Claude and on Codex | Twenty questions per lesson in the lab | begun: whole answers on Claude (Sonnet 5.6 low) took 3.0 s in the median, 4.1 s at most, over 14 calls on 24 December 2026, and 4.3 s and 5.7 s in the Saalfeld lesson; Codex, and the time until the voice begins, open |
| V-88 | The agent judges explanations correctly: it accepts right ones in unusual words and refuses fluent wrong ones | Labelled explanations per lab lesson, checked by the operator | begun: 14 of 14 cases as intended in the orbit lesson and, after one point asked for less, 9 of 9 explanations in the Saalfeld lesson (`evals/lesson_lab/ask_cases.py`), labelled by the lesson's author, not yet checked by the operator |
| V-89 | Cues found by a speech recogniser land on their words, on every speech route; clips spoken in one go sound natural | Listening test with the orbit lesson | begun: with the local Qwen the cues land on their sentences in a run at real speed; the listening test is open |
| V-90 | A session in restricted mode can read its screenshots, and its judgement of them is reliable | Lab lessons with planted visual mistakes | open |
| V-91 | The sandboxed frame loads its scene and cannot reach the network, the player's page or the Studio | Tests in Chrome or Edge, Firefox, and Safari on an iPad | open |
| V-92 | The headless browser: the installed Chrome or Edge is enough on Windows, macOS and Linux, and in CI | Step 3, without a browser download if possible | open |
| V-93 | A lesson moves smoothly on the operator's tablet | Lab, then step 2 | open |

## 14. Testing

The [testing rules](../../AGENTS.md#rules-for-the-tests-themselves) hold: no real model call, no network, no speech call.

- **Python:** the contract, the lanes, the run's stages and resume with a fake CLI, the lesson server's guards (no route
  into the Studio, no token, foreign origins refused), the deleted folders of live calls, and the check results with
  recorded browser answers.
- **Browser logic** (`node --test`): the player's steps, waiting, grabbing and continuing, training, and the messages it
  must refuse.
- **In a real browser:** the scene contract and the sandbox, on small scenes written for the test.
- **Evals by hand:** the planted mistakes of step 3 and the explanations of V-88.

New modules get their line in the [source-to-test map](../../AGENTS.md#source-module-to-test-modules).

## 15. Not in this plan

- Learner profiles, progress, repetition over days, and adapting to earlier mistakes. They need stored results
  (decision 8).
- Creating a lesson from the lesson page.
- Accounts, hosting, and a public library of lessons.
- Offline lessons on a tablet, and speaking through the browser's microphone. Both need an encrypted connection.
- Turning finished podcast episodes into lessons automatically. A series lends its research, not its script.

## Sources

- **Code and docs at `e49d471`:** `story_agent.py`, `elevenlabs_speech.py`, `research_models.py`, `studio.py`,
  `models.py`, `runner.py`; [SCRIPTS](../SCRIPTS.md), [TEACHING](../TEACHING.md), [AUDIO](../AUDIO.md),
  [SECURITY](../SECURITY.md).
- **Generated simulations are often wrong:** in the benchmark InteractScience, with 30 models, most fail an
  inclined-plane task ([arXiv 2510.09724](https://arxiv.org/html/2510.09724v1), search summary only).
- **Similar products:** Google's [Learn Your Way](https://blog.google/products-and-platforms/products/education/learn-your-way/)
  and [generated learning interactives](https://research.google/blog/the-future-of-practice-enabling-teachers-to-create-learning-interactives-with-generative-ui/).
- **Account terms:** [Anthropic](https://www.anthropic.com/legal/consumer-terms?error=error_code),
  [OpenAI, EU](https://openai.com/policies/eu-terms-of-use/).
- **The discussion with the operator** on 24 December 2026.
