# Lesson lab

Step 1 of the [Interactive Lessons Plan](../../docs/specs/2026-12-24-interactive-lessons-plan.md#11-steps): lessons built
by hand, with a first simple player and a live agent, revised until the operator finds them good. The lab shows how a
lesson should feel. It is not the product: no run kind, no Studio place, no fixed format yet.

| Lesson | Kind | State |
| --- | --- | --- |
| [moon](lessons/moon/lesson.json): „Warum fällt der Mond nicht herunter?“ | a rule, quick lane | fourth version, 24 December 2026: "good enough", about 6 of 10, better than the others in every way, not perfect; what is missing is not named yet |
| [saalfeld](lessons/saalfeld/lesson.json): „Warum wechselte Saalfeld so oft den Besitzer?“ | a world, researched | first version, 25 December 2026, from an [explanation](lessons/saalfeld/explanation.md) the operator agreed to; their verdict is open |
| Why does an agent answer wrongly although the right document is there? | a system, researched | after Saalfeld |

**What the rejected versions of the orbit lesson taught:**

| Version | Verdict | So now |
| --- | --- | --- |
| 1: flat sketch, a browser's voice | ugly and lazy, terrible sound | The voice is recorded, the picture is drawn with care |
| 2: a film in three dimensions with NASA's pictures | "the same bad explanation, only in hi-fi" | The explanation is agreed as plain text before anything is built |
| 3: pull at the passing Moon, first in tugs, then steadily | not true: where does the speed come from, the Moon pulls too, and it is moving away; the photographic look and the voice cut from many clips are creepy | What is really going on is listed first, and nothing shown may contradict it. The picture is schematic, and each passage is spoken in one go |

## The two lessons

**The orbit lesson tells where the Moon comes from.** It is what did not fall back down.

1. The Earth pulls at the Moon as it pulls at you. Why does it not fall? Time runs back 4.5 billion years.
2. You steer another body into the young Earth. Past it, or right into its middle: no Moon. A glancing blow: debris
   everywhere.
3. You throw a piece of debris yourself until you have seen all three: it falls back, it stays up there, it is gone.
4. All of it at once. What stays gathers into the Moon.
5. Both pull, equally hard. You drag the Moon around, and the sea follows it.
6. The Earth turns faster than the Moon goes around and carries the tides ahead of it, and they pull the Moon forward.
   You turn the Earth until today, and the Moon moves away while the days grow longer.
7. Training: Mars's moon Phobos goes around faster than Mars turns. What becomes of it? Then answer a friend.

Curved spacetime is a prepared answer to "How does the Earth pull, without a rope?": two walkers set out side by side for
the north, neither turns, and they meet at the pole.

**The Saalfeld lesson tells what a promise was worth.** Cologne had the parchment, the counts had the town.

1. Saalfeld from above: toll, mint, mill and court. You tap them, and coins fall into the lord's chest.
2. From hand to hand over 200 years: a king gives the place to an enemy, his daughter to the church, an emperor gets it
   back in exchange. Each needs it for something else.
3. You are King Otto and need the archbishop of Cologne. You hand him Saalfeld on parchment, "for ever". Then his rival
   promises him the same town. You look: whose flag flies over it? Nobody knows.
4. You need the counts next door, and this time you give the town only as a pledge, "until I pay".
5. Guess: which of the two promises lasts longer? You drag the years on until 1389 and see who comes, goes and stays.
6. Training: Rothenburg was pledged too. Why does it get free? Then explain Saalfeld to a friend.

Its picture has a grammar of its own: the flag over the town says who has it, the parchment in a hand who was promised it,
the red thread who may redeem it, and the band at the top whose it was in each year. What nobody knows is grey and dashed.

## Play it

```powershell
.\.venv\Scripts\python.exe evals\lesson_lab\voice.py moon --voices Aiden Vivian  # once: the narration, 5 to 25 minutes a voice
.\.venv-tts\Scripts\python.exe evals\lesson_lab\hear.py moon Aiden Vivian        # once: when each word is spoken
.\.venv\Scripts\python.exe evals\lesson_lab\serve.py        # http://127.0.0.1:8770, or /?lesson=saalfeld
.\.venv\Scripts\python.exe evals\lesson_lab\serve.py --lan  # also for a tablet in the home network
```

- **Voice:** the start screen offers every recorded voice and plays a sample when you change it. `voice.py` uses the
  product's local Qwen, free and without a key, and records only new or changed texts. `--engine elevenlabs` uses the
  ElevenLabs key and credits instead. Without a recording the browser's own voice reads.
- **Picture and voice:** a passage is one take. Marks such as `{moon}` in its text are cues: `hear.py` finds out when the
  words around them are spoken, and the player changes the picture then. Without `hear.py` the player estimates.
- **The other lesson** is linked on the start screen. Commands that take `moon` take `saalfeld` as well.
- **Listen before you trust it:** Qwen babbles now and then. `hear.py` also compares what it hears with the text and names
  the doubtful clips; `voice.py --only <clip> --seed 8` records them again.
- **Live agent:** Sonnet 5.6, effort `low`, on the Claude subscription. Questions and answers are not kept. Without the
  agent the prepared questions still work. Qwen is too slow for a live answer, so the answer stands in the panel, and is
  read aloud only where the browser has a voice that sounds like a person (Edge).
- **Microphone:** browsers allow it only on `127.0.0.1` or over HTTPS, so on a tablet you type, or use its keyboard's
  own dictation. In Chrome and Edge, speech recognition sends the audio to the browser's maker.

## How it is built

| File | Content |
| --- | --- |
| `lessons/<id>/lesson.json` | The steps: what is said, shown and asked, the prepared answers, what the live agent may show, and what counts as understood |
| `lessons/<id>/scene.js` | The picture: its views, its cues and what the learner can do. No clock, sound or network of its own |
| `lessons/<id>/draw.js` | What things look like: Earth, Moon and debris; the town, the people, the parchments |
| `lessons/<id>/cases.json` | What learners might say to the live agent, and whether an explanation counts |
| `lessons/<id>/learner.mjs` | How `check.mjs` plays the lesson, wrong tries included |
| `lessons/moon/physics.js` | Gravity, the impact's outcomes, what becomes of a piece of debris, and how distance and day length belong together. The scene moves things by it |
| `lessons/moon/land.js` | The outlines of the continents, seen from the north and from the south |
| `lessons/saalfeld/history.js` | The years, owners, kings and amounts the picture goes by |
| `lessons/saalfeld/land.js` | Coasts and rivers between the North Sea and the Danube |
| `player/` | Performs any lesson: voice, cues, pauses, waiting for the learner, the question panel, a few quiet sounds; `stage.js` is a scene's clock, events and pen, so far used by Saalfeld |
| `serve.py` | Serves the player and the lessons, nothing else of the project, and asks the live agent |
| `voice.py` | Records the narration; the clips are git-ignored |
| `hear.py` | Times the words and checks them, with a speech recogniser (Whisper, a download of about 1 GB) |

- **Colours mean something throughout:** in the orbit lesson blue is the Earth's pull, yellow the Moon's, red a body's own
  motion; in Saalfeld each lord has a colour, and red is what the learner decides.
- **What is simplified** stands on the last screen („Was hier vereinfacht ist“) and in `simplified` in the lesson.
- **Continents, coasts and rivers** come from [Natural Earth](https://www.naturalearthdata.com/), public domain. Everything
  else is drawn by the code.
- **The history** comes from the Orlagau project's research and its episode 8. The project is git-ignored, so the facts the
  lesson relies on stand in its `explanation.md`.

## Checks

By hand; none of them runs in CI.

```powershell
node --test evals/lesson_lab/lessons/moon/physics.test.mjs          # the physics and every number the lesson says
node --test evals/lesson_lab/lessons/saalfeld/history.test.mjs      # the years and amounts against what is said
node evals/lesson_lab/check.mjs --lesson saalfeld --size 390x844    # plays the whole lesson, about half a minute
.\.venv\Scripts\python.exe evals\lesson_lab\ask_cases.py saalfeld   # 14 real live-agent calls
.\.venv\Scripts\python.exe evals\lesson_lab\voice.py moon --dry-run # which texts still need a recording
.\.venv-tts\Scripts\python.exe evals\lesson_lab\hear.py moon Aiden  # does the voice say what it should
```

`check.mjs` plays the lesson in a hidden Edge or Chrome with real pointer events: it gets
things wrong first, such as missing the Earth or dropping the parchment in the middle of nowhere. It asks a question in the middle of a step, pauses, and closes
the panel while something is still being shown. It fails on an error in the page, a request to another server, a cue the
picture does not know or a step that does not end, and saves pictures to look at (`--out`).
Whether the picture fits the words is not checked; that takes eyes.

## Results

### The orbit lesson, fourth version, 24 December 2026

- **Lesson:** plays to the end at 1180×820, 820×1180 and 390×844 without an error or a foreign request, interruptions and
  wrong tries included. At real speed with sound, in both voices, every cue came within a tenth of a second of its
  sentence, at 61 frames a second at 1180×820 on the operator's desktop. Up to the explanation it takes just under five
  minutes.
- **Facts:** a separate model call (Opus 5.6) checked every sentence; nine wordings were corrected, such as how sure
  researchers are of the impact. The physics tests hold every number the lesson says.
- **Voice:** 20 passages of 8 to 43 seconds in Aiden's and in Vivian's voice, each spoken in one go. The recogniser
  names one as doubtful, and it differs only in numbers written as digits. How the voices sound, no program can say.
- **Live agent (V-87, V-88):** 14 of 14 cases judged as intended, median 3.0 s, longest 4.1 s, four calls at a time. Among
  them right explanations in unusual words, which it accepted, and a prompt injection and the typical misconceptions,
  which it refused. The author of the lesson wrote and labelled the cases, so this is a first sign, not the measurement
  the plan asks for. Codex is not measured.
- **Operator's verdict:** about 6 of 10, "good enough".
- **Open:** what keeps it from more, and how smoothly it moves on a tablet (V-93).

### The Saalfeld lesson, first version, 25 December 2026

- **Lesson:** plays to the end at 1180×820, 820×1180 and 390×844 without an error or a foreign request, interruptions and
  wrong tries included. At real speed every cue came with its sentence, in both voices, at 57 to 59 frames a second at
  1180×820. Up to the explanation it takes about four and a half minutes.
- **Voice:** 24 passages in Aiden's and in Vivian's voice. The recogniser names five and four as doubtful, nearly all for
  numbers written as digits; it stumbles over the name Ezzo in both. How the voices sound, no program can say.
- **Picture:** the first run at real speed showed what the fast one hides: ten seconds of nothing but a map (now the four
  hundred years fly past once), and a picture that fell behind the voice on a busy computer (now it catches up).
- **Facts:** two simulated readers and a historian (Opus 5.6) read three drafts of the text and once the spoken words. The
  tests hold the years, kings, distances in time and the weight of the silver against what is said. What the sources do
  not settle is dashed, and stands under "Was hier vereinfacht ist".
- **Live agent (V-87, V-88):** in the first round 13 of 14 cases as intended, median 4.3 s, longest 5.7 s. It refused a
  right explanation that left out the sale; the point asked for too much and was loosened. After that all 9 explanations
  as intended. The author of the lesson wrote and labelled the cases here too.
- **Operator's verdict:** open.
