---
title: Audio
doc_type: business-logic
status: current
last_reviewed: 2026-12-30
covers:
  - src/podcast_automate/audio.py
  - src/podcast_automate/speech.py
  - src/podcast_automate/google_speech.py
  - src/podcast_automate/elevenlabs_speech.py
  - src/podcast_automate/parallel_speech.py
  - src/podcast_automate/speech_takes.py
  - src/podcast_automate/music.py
  - src/podcast_automate/episode_audio.py
  - src/podcast_automate/expression.py
  - src/podcast_automate/spoken_forms.py
  - src/podcast_automate/qwen_worker.py
  - src/podcast_automate/voice_samples.py
  - src/podcast_automate/content_text.py
  - src/podcast_automate/transcription_check.py
  - src/podcast_automate/prompts/audio_expression.txt
  - src/podcast_automate/prompts/audio_expression_backchannels.txt
  - src/podcast_automate/publish_kit.py
  - src/podcast_automate/prompts/publish_kit.txt
  - src/podcast_automate/prompts/podcast_kit.txt
  - src/podcast_automate/execution.py
  - src/podcast_automate/studio.py
  - src/podcast_automate/studio_worker.py
  - src/podcast_automate/cli.py
  - scripts/gemini-tags-test.py
---

# Audio

How an approved script becomes an MP3 episode with chapters, transcript and show notes, recorded locally with Qwen,
with Gemini through Google's own API (two hosts per request, the default for Gemini since 2026-10-06), with
ElevenLabs (Text to Dialogue), or with Gemini via OpenRouter (one segment per request). A project records with local
Qwen until the settings page's **Audio** section, or the project's own speech choice, names another provider
(`speech.selected_audio`).

## Recording flow

Audio is produced only after an explicit approval and passed blocking checks; what the approval is bound to and
which checks must pass: see [Human approvals](BUSINESS_LOGIC.md#human-approvals).

### In the Studio

The guided flow ends on the page **Recording** („Vertonung“):

- The checkbox confirms the script state you have read, with the provider and the voices shown.
- For Gemini, the approval card, the batch approval and the queue show the scope beforehand: the minutes estimated
  at the planning rate ([Episode and series length](BUSINESS_LOGIC.md#episode-and-series-length)) and the characters
  of the spoken text, without a price, because the price cannot be checked offline.
- Only **Generate audio** („Audio erzeugen“) starts the recording; when the episode has to wait for a free place, the
  button reads **Approve and queue** („Freigeben und einreihen“; see [Queue](#queue)).
- For Gemini, progress, stopping and resuming are separate per episode.
- All finished recordings are listed under **Listen to all finished episodes** („Alle fertigen Folgen anhören“), one
  row per episode with its length, its state and an MP3 download, also while further episodes are being recorded. ▶
  plays it in one player docked at the foot of the page, with speed, previous and next; an episode in parts plays its
  parts in a row. Where each recording stopped, which were heard to the end and the speed are kept in the project
  (`studio/reader_state.json`), so listening goes on where it stopped, also on another device (why: D-163). The page
  says once what older recordings differ in. **Listen to the podcast** („Podcast anhören“) (listen to the
  podcast) on the overview leads there.
- Earlier recordings stay available and are marked as an earlier version when text, provider or voices have changed
  since.

The two hosts need two different voices. Switching the provider does not carry an earlier approval over to another
provider's calls. A resumed audio run keeps the model, voices, style and text it started with; only the OpenRouter or
Google key may be renewed (see [Runs, resume and input binding](BUSINESS_LOGIC.md#runs-resume-and-input-binding)). A
raised limit or a longer time limit saved meanwhile no longer blocks the resume: the audio run binds its operational
fields as its snapshot recorded them, except Qwen's sound fields.

On the command line, `pla audio` records one reviewed episode with Qwen (see [Commands](PRODUCT.md#commands)).

A recording binds its script run's own research run (completed, with its own outputs intact), not the project's
newest research: new focus questions or a new research run do not keep a published episode from being recorded
again (the user's decision of 2026-11-14; why: D-230).

### Segments, cache and assembly

- Qwen and Gemini via OpenRouter render each stored speaker segment separately; Gemini through Google renders a
  passage of several consecutive segments of both hosts in one request (see [Passages](#passages)). The whole
  episode is never produced in a single TTS call. A longer turn can be split into several segments of the same
  speaker.
- The structured direction controls speaker assignment, pauses and chapters; assembly orders the segments, sets the
  pauses and builds the episode automatically, so nobody has to operate an audio editor.
- FFmpeg and ffprobe do the assembly and the measurement. Unintended silence at the edges may be corrected; speech
  sounds and planned thinking pauses must be kept (tagged pauses: see [Pause trimming](#pause-trimming); a stray
  sound at a passage's end: see [Stray sounds](#stray-sounds-at-a-passages-end)).
- The cache key covers provider, model revision, voice, spoken segment text, pronunciation and TTS settings,
  including any seeds used. Only changed or missing segments are rendered again. Failed episodes can be resumed one
  by one.
- The montage's temporary files go into the run folder (`runs/<run_id>/mix-*`), and every montage first removes the
  `mix-*` folders a hard stop left there and in the export folder, so a stopped montage leaves no gigabytes of WAVs.
- **Spoken symbols** (why: D-232). `<`, `>` and `|` in a segment's text or a spoken form are spoken as words: German
  „weniger als“, „mehr als“, „höchstens“ (`<=`), „mindestens“ (`>=`), English "less than", "more than", "at most",
  "at least" (`episode_audio.SYMBOL_WORDS`); `->`, `<-`, `<->`, `=>` and `<=>` become →, ←, ↔, ⇒ and ⇔
  (`ARROW_SIGNS`); a lone `|` is dropped. The expression layer's own tags stay. Before, ElevenLabs dropped the words
  inside an unknown `<…>`, and `|x|` in a script became the other host's reaction.
- **Engine files as LF text** (why: D-233). A run binds `speech.py`, `google_speech.py`, `elevenlabs_speech.py` and
  `qwen_worker.py` by the hash of their LF form (`worker_sha256`); the raw and the CRLF hash stay accepted on resume,
  and `.gitattributes` writes the four files with LF on every checkout. Before, a Windows checkout (CRLF) and a clone
  or the wheel (LF) bound different bytes.
- Real speaker overlaps and scene-wide stage directions are not implemented. A podcast may have one piece of music
  ([Music](#music)); other audio extras: see [Out of scope](PRODUCT.md#out-of-scope).

### Errors

Missing or damaged files, empty output, conspicuous silence, level errors and an implausible duration lead to a
targeted check and a limited number of repair attempts. An error that persists is reported with the segment id and
blocks the affected final export:

- Every take of an API route passes the [plausibility check](#plausibility-check-of-api-takes).
- **A passage the provider answers without audio** (it refuses the content, or answers with words) is asked for once
  more. Twice without audio stops the run with `speech_refused`, which names the segments and what the provider said;
  resuming only meets the same passage, so the way on is another wording or
  [spoken form](#per-segment-spoken-form) and a new recording, which takes every finished passage from the cache.
- An error about one passage (`invalid_speech`, `invalid_audio`, `speech_refused`, a rejected request) opens with its
  segments; every error of a speech route carries them in `details.segment_ids` (`speech_takes.in_passage`).
- A segment file that is missing or silent, or whose hash, voice or text does not match the job, stops the run with
  `invalid_audio`; a missing or silent one is named by its segment id.
- A failed loudness measurement stops with `loudness_failed`.

### Output format and chapters

- The standard format is MP3 (192 kbit/s), 44.1 kHz, stereo, loudness-normalised to -16 LUFS (see
  [Loudness](#loudness)).
- Chapter marks are produced from the actual audio timeline and embedded in the MP3.
- **One episode is one MP3**, whatever its length; the montage sets no length limit, because the script check bounds
  an episode before the recording ([Episode length](BUSINESS_LOGIC.md#episode-length)). Until 2026-10-04 an episode
  over 30 minutes was split into parts of at most 30 minutes; recordings made then keep their parts. (why: D-128)

### Music

A podcast may have one piece of music, which the montage plays before the first word, at every chapter change and
after the last word (`music.py`, `audio.assemble`; why: D-189). `<project>/studio/music.json` names the piece under
`studio/music/` with its SHA-256, its tempo (`bpm`, four beats a bar), where the chapter change's bars begin in it
(`chapter_from_seconds`) and its credit (`title`, `author`, `source`, `license`). There is no Studio form for it yet.

- **Opening:** the piece plays four bars alone, dips by 14 dB half a second before the first word, stays under the
  speech for two bars and fades out over two.
- **Chapter change:** half the chapter pause, two bars of the piece from `chapter_from_seconds`, and the new
  chapter's first word on the bar after them, while the music dips just before it and fades out over one bar.
- **Ending:** the piece comes in at −14 dB three bars before the last word, rises half a second after it, plays four
  bars and fades out over two.
- Alone it plays 3 LU under the speech's measured loudness (`audio.MUSIC_BELOW_SPEECH_LU`); the loudness pass then
  measures speech and music together. Its bars go into the speech track as silence, so `timeline.json` stays
  measured and lists the places under `music`; `audio_report.json` names the piece and its gain.
- A chapter mark begins with its music, the first at 0:00, and the last ends with the music after the last word.
- **Binding:** a recording binds the record (`inputs.json` `music`, the decision and `audio_latest.json`), and an
  approval names its hash beside the audio choice's (`music.music_hash`, the Studio's `music_hash`). Another piece or
  credit needs a new approval, and a file changed under its name stops with `music_changed` before anything is
  recorded. A project without music records and hashes as before.
- A recording made before the music came is not current any more ("changed: music" („geändert: Musik“)). Since the music is mixed in
  the montage only, recording such an episode again takes every take from the cache: a new approval, no new speech.
- **Montage-only re-recordings** (why: D-231). When only the music, the tempo or the AI marking differ, the bulk
  approval „Mit Musik neu zusammensetzen“ (`run_episode_audio(keep_recorded_tags=True)`, stored in the run's
  `inputs.json` for a resume) speaks the expression tags the latest recording spoke, so nothing is spoken again. An
  approval on the episode's own card covers the reading shown there, so since 2026-12-23 it speaks that reading, and
  where the tags were placed again since the last recording, the passages they changed are spoken anew. Without a
  reading both speak the recorded tags. The expression switch
  must be the same as at that recording; one turned on or off makes it a new recording. A recording whose MP3
  lacks the AI marking (`audio_report.json` without `ai_marking_embedded: true`) counts as outdated with the reason
  `ai_marking` („KI-Kennzeichnung“) and is offered in the same card as the music-only ones, assembled again from the
  cache. All 64 recordings current in the user's projects on 2026-11-14 were marked.
- Show notes, the episode's companion kit (`description.txt`, `sources.md`) and the podcast's `sources.md` name the
  piece as its license asks, in the podcast's language (`content_text` `music_credit`), never written by a model. The
  podcast's descriptions leave it out, since every episode's description carries it (D-194).

### Production estimate and logging

Before production, the scope is shown and, as far as the pilot allows deriving them, render time and storage needs
(the Studio's estimate: see [In the Studio](#in-the-studio)). The run logs the actual render time, cache use and the
subscription usage data that is available; remaining quota that is unknown is shown as unknown. Estimated API dollar
values reported by a CLI are not subscription costs that were actually charged.

## Qwen

- Qwen3-TTS runs locally in a separate environment (`.venv-tts`) as its own worker process (`qwen_worker.py`).
- Model variant, model revision, voices and the AMD runtime were fixed and tested on the target computer on
  2026-09-13. Setup and pinned versions: [Set up local Qwen on Windows](OPERATIONS.md#set-up-local-qwen-on-windows)
  and [on macOS and Linux](OPERATIONS.md#set-up-local-qwen-on-macos-and-linux).
- `pla init` writes the Qwen revision this computer already uses into `runtime.tts_revision` instead of leaving
  `main` (why: D-099). When none is known, it says so, and the commit of the loaded model has to be entered in
  `project.yaml` before the first Qwen recording.
- The installed CustomVoice model has nine built-in voices (`speech.QWEN_VOICES`, see
  [Providers and models](PRODUCT.md#providers-and-models)).
- The language is part of a Qwen segment's cache key, as are the worker and package versions. Run again with the same
  settings, valid segments come from the cache and only the assembly runs again.

## Gemini via Google

The listening rounds of 2026-10-06 (`.studio/hoerproben/make_hoerproben.py`, Ontologies episode 1) chose this route
(why: D-133): two hosts speaking in one request sounded markedly more like a conversation than segments recorded one
by one, and the user found the voices of the per-segment recordings too clean and the mood monotonous. In the Studio,
choose **Gemini TTS · Google** in the **Audio** section of the [Settings page](STUDIO.md#settings-page) and store
the **Google key** („Google-Key“) there; the OpenRouter key stays for OpenRouter text, Jev and the OpenRouter route.

### The speech request

- `POST https://generativelanguage.googleapis.com/v1beta/interactions` (`google_speech.GOOGLE_SPEECH_ENDPOINT`), the
  key only in the `x-goog-api-key` header, never in the URL. The model is the chosen `speech.GEMINI_MODELS` entry
  without OpenRouter's `google/` prefix (`gemini-3.8-flash-tts`).
- One `text` item per turn (consecutive segments of one host joined), each with `speech_metadata` naming its
  speaker and its role's style; `generation_config.speech_config` is `{"speakers": [...]}` with the two voices.
  Until 2026-10-23 it also carried `"mode": "conversational"`, which Google refuses since („Unknown parameter
  'mode'“); the request without it asks for the same conversation, so cached passages stay valid. A passage where only one host speaks uses the single voice (`[{"voice": ...}]`) and leaves out
  the listener reactions, which need the other host.
- The answer carries a base64 WAV (24 kHz, mono, 16 bit) in the audio item of its `model_output` step; another
  format, a text-only answer or an empty one stops with `invalid_audio` and stores nothing.
- The speaker names in the request are `Alex` and `Robin` (`google_speech.SPEAKER_NAMES`), gender-neutral and never
  spoken, so no name hints at who explains.
- Verified live on 2026-10-06 with `gemini-3.8-flash-tts`: single voice, two speakers, the style field (two styles
  of the same sentence sound clearly different), listener reactions in pipes and a 3.7-minute passage of 20 turns in
  one answer. German was not part of the listening rounds (see the verification list of the active plan).

### Passages

A passage is a run of consecutive segments of one chapter and scene (`google_speech.plan_passages`), at most 3,600
characters of script text and 20 segments (`MAX_PASSAGE_CHARACTERS`, `MAX_PASSAGE_TURNS`) (why: D-134):

- A chapter is cut into as few passages as the bounds allow, at the segment boundaries nearest equal shares of its
  text, so no short remnant is left; a single segment over the bounds is a passage of its own.
- The cut is made on the script text only: a spoken form or newly placed tags never move a boundary, so a change
  records again only the passage that contains it.
- A passage never crosses a chapter, so chapter marks stay measured. Pauses ([Pause minimums](#pause-minimums)) go
  between passages by the rule of a passage's last segment; inside a passage Gemini paces the turns itself.
- The cache key (`google_speech.passage_settings`) holds each segment's script text and spoken form where it
  differs, the voices, styles and speaker names of the hosts who speak in it, the model, the language and the
  adapter version (`google_speech.GOOGLE_SPEECH_VERSION`). A run binds `google_speech.py` (`worker_sha256`) and the
  passage rule (`passages`) in its inputs. The cache lies in `cache/audio/google/`.
- The [plausibility check](#plausibility-check-of-api-takes) judges a passage as a whole; a failure names its
  first and last segment.
- A passage holds at most two hosts (`MAX_PASSAGE_SPEAKERS`), since Google's speech takes at most two speakers per
  request. Only a script of [three hosts](#three-hosts) has more: its scenes are first cut where a third host would
  join (`google_speech.speaker_runs`), then by the bounds above. Such a recording binds the rule with
  `max_speakers: 2` (`google_speech.passage_rule`); a script of two hosts is cut and bound exactly as before.

### Style and roles

- Each role has a short style in English, as Google recommends (`speech.RoleStyles`, at most 80 characters; a long
  direction makes the voice drift). The presets (`speech.STYLE_PRESETS`) are the listening rounds; **Curious, eager for what comes next** („Neugierig, gespannt auf das, was kommt“) is the default, the user's choice of
  2026-10-06 (why: D-135). The fields can also be overwritten with own words or left empty. Styles are Google's and ElevenLabs' only
  ([ElevenLabs](#elevenlabs)).
- **Swap roles from episode to episode** („Rollen von Folge zu Folge tauschen“, `AudioChoice.alternate_roles`): in
  every even-numbered episode the two voices swap, so each voice is the expert in turn; voice A explains in episode 1
  (`AudioChoice.for_episode`). The roles in the script stay host_a explains and host_b asks; only the voices swap.
  The approval and the run inputs hold the choice itself, the report and the show notes the episode's voices.
- Default voices of the route: Erinome (explains in episode 1) and Sadachbia (asks).
- A third host has a style of its own, **Style of host C** („Stil von Host C“) (`AudioChoice.third_style`); unset, it speaks without one.
  Alternating roles never move the third voice.
- **▶ Conversation sample** („▶ Gesprächsprobe“) on the settings page plays a short conversation of four turns with
  exactly the selected voices and styles and the pace of the sample's language
  ([Speaking pace per language](#speaking-pace-per-language)), with a pause tag and a listener reaction, in German or English;
  **▶ With swapped roles** („▶ Mit getauschten Rollen“) plays it with the roles swapped. A sample that does not exist yet is made after a
  confirmation with one short request on the Google key (`voice_samples.generate_pair`) and is then played from
  `projects/voice-samples/google/<language>/<fingerprint>/` without a further request.

### Keys, errors and limits

- Key handling: see [Secrets and keys](SECURITY.md#secrets-and-keys). Without a Google key the run stops before any
  request with `google_key_required`.
- Google answers a wrong key with 400 `API_KEY_INVALID`; it and 401/403 stop with `google_authentication`. Another
  rejected request (400, 404, 413, 422) stops with `google_speech_request`. Google's own short message is kept in
  both, without credentials: it names the voice, model or quota at fault.
- A 429 waits Google's `retryDelay` (else 5, 10, 20, 40, 60 seconds), shared by every recording of the workspace,
  up to eight times (`google_speech.RATE_LIMIT_RETRIES`); a per-day quota (`quotaId` with `PerDay`) does not wait
  and stops at once with `google_quota` (status `waiting_for_quota`). 500, 502, 503, 504, a cut transfer and a reset
  connection are requested twice more; a lasting connection error stops with `google_connection`. A transfer counts
  as cut when less arrives than the answer's `Content-Length` declares (`speech_takes.whole_answer`).
- A passage of 20 turns hides a single skipped turn better from the plausibility check than a segment does, and Google
  returns no times per turn; the listening review stays the acceptance.

## ElevenLabs

The listening round of 2026-10-19 (`.studio/hoerproben/elevenlabs_probe.py`, Orlagau episode 1 in German) tried
ElevenLabs v4 with the voices of the user's own account; the user chose Pauli to explain and Thomas to ask (why:
D-176). In the Studio, choose **ElevenLabs · v4** in the **Audio** section of the
[Settings page](STUDIO.md#settings-page), or as a project's own choice ([A project's own speech
choice](#a-projects-own-speech-choice)), and store the **ElevenLabs key** („ElevenLabs-Key“) there.

### The speech request

- **Model:** „Eleven v4 Turbo“ by default (why: D-301), or „Eleven v4“ at twice the credits, chosen under "Speech
  model" („Sprachmodell“) on the settings page or in a project's own choice. A Turbo take is cached apart from a v4
  take of the same passage (the model is in its key), so switching records anew. Measured on 2026-11-10 with one Geld
  verstehen passage (three voices, with context, 1,547 characters sent): v4 750 credits, Turbo 375, both about 90
  seconds; blind, the user heard Leo's voice a little lower in quality with Turbo (why: D-196). ElevenLabs' docs name
  Turbo only for the dialogue WebSocket; its HTTP Text to Dialogue took it with three voices and the context.
- `POST https://api.elevenlabs.io/v1/text-to-dialogue/with-timestamps?output_format=pcm_24000`
  (`elevenlabs_speech.ELEVENLABS_ENDPOINT`), the key only in the `xi-api-key` header. The body is the passage's turns
  as `inputs` (`text`, `voice_id`), `model_id` `eleven_v4` or `eleven_v4_turbo` (`speech.ELEVENLABS_MODELS`, see
  below), `language_code` `de` or `en`,
  a fixed `seed` (42, best effort), and `previous_text`/`future_text`: at most 100 characters of the passage before and
  after in the same chapter, so the delivery runs on across a cut.
- The answer carries the audio as base64 PCM (24 kHz, mono, 16 bit) and the start and end of every turn
  (`voice_segments`); the cache record keeps them with the credits ElevenLabs reports (`character-cost`) and its
  request id. Verified live on 2026-10-19: the 12 samples and the Orlagau series, 47,543 characters of episode 1 cost
  10,449 credits.
- The voices are the account's, named by their ids (20 letters and digits, `speech.VOICE_ID`); no list is fixed. The
  settings page and the project panel list them through the Studio (`/api/elevenlabs/voices`,
  `elevenlabs_speech.account_voices`), the account's own voices first. v4 speaks German fluently with any voice; a
  voice's own accent stays only in its own language.

### Passages and the reading

- Passages as on Google's route ([Passages](#passages)), but at most 1,600 characters of script text and 20 segments
  (`elevenlabs_speech.MAX_PASSAGE_CHARACTERS`, `PASSAGE_RULE`): ElevenLabs advises at most 2,000 characters per
  dialogue request, and the tags and the other host's reactions add some. A passage over 2,000 characters refuses the
  recording before anything is requested, naming its segments (`invalid_speech`), so no credits are spent on it.
- A host who speaks only a reaction in a passage is part of its cache key. An old take of such a passage is adopted
  without a request when ElevenLabs' stored `voice_segments` show today's voices, else the passage is asked again
  (see V-81).
- The expression layer's reading is Gemini's ([Expression tags](#expression-tags)) and is spoken in ElevenLabs' words
  (`elevenlabs_speech.passage_turns`): each tag becomes its square-bracket counterpart (`<sigh>` → `[sighs]`,
  `<short pause>` → `[short pause]`, `<breath>` → `[inhales]`), a listener reaction `|mhm|` a short turn of the other
  host („Mhm.“), and each role's style ([Style and roles](#style-and-roles)) a leading tag of its first turn in a
  passage. Square brackets of the script itself („[sic]“, „[der Autor]“) are sent as round ones and „[…]“ as an
  ellipsis, because ElevenLabs performs what stands in square brackets; the cache key keeps the script's own text. A
  reading of its own in ElevenLabs' larger tag vocabulary is not built yet.
- Styles, "Swap roles from episode to episode" and the calm delivery ("unhurried" („ohne Eile“)) apply as on Google's route; the
  conversation sample is Google's only.

### Keys, errors and limits

- Key handling: see [Secrets and keys](SECURITY.md#secrets-and-keys). Without an ElevenLabs key the run stops before
  any request with `elevenlabs_key_required`.
- Used-up credits (`quota_exceeded`, 402) stop with `elevenlabs_credits`; a refused key (401, 403) with
  `elevenlabs_authentication`; a rejected request (400, 404, 413, 422) with `elevenlabs_speech_request`. ElevenLabs'
  own short message is kept, without credentials.
- A 429 is the plan's limit on parallel requests (Starter 3, Creator 5, Pro 10) or a busy ElevenLabs; it waits and
  asks again up to eight times, with ElevenLabs' own throttle file for the workspace
  (`projects/.elevenlabs_throttle.json`, `elevenlabs_speech.shared_throttle`), so it never slows Gemini. After that
  the episode stops with `elevenlabs_busy`; the Studio therefore records at most three ElevenLabs episodes at once
  ([Parallel recording and queue](#parallel-recording-and-queue)). 500, 502, 503, 504, a cut
  transfer and a reset connection are requested twice more; a lasting connection error stops with
  `elevenlabs_connection`.

## A project's own speech choice

A project may speak with a choice of its own instead of the settings page's (`studio/audio_own.json`,
`speech.own_audio`) (why: D-177): one podcast spoken by ElevenLabs while the others keep the workspace's route. It
holds first, then the settings page's, then the project's `studio/audio.json` (`speech.selected_audio`). The
recording page's panel **This project's speech provider** („Sprachanbieter dieses Projekts“) sets it (route, two voices, alternating roles; pauses,
styles and pace come from the choice in force) and **Back to Settings** („Wieder wie Einstellungen“) removes it
(`POST /api/projects/<id>/audio_own`). As with any other change of the choice, every episode then needs a new
approval, and finished recordings count as older.

## Gemini via OpenRouter

In the Studio, choose **Gemini TTS · OpenRouter (segment by segment)** („Gemini TTS · OpenRouter (Abschnitt für Abschnitt)“) and both voices in the **Audio** section of the
[Settings page](STUDIO.md#settings-page); the chat does not set them. The audio choice is a workspace setting
([Studio settings](CONFIGURATION.md#studio-settings)), saved separately from the text model (which can still be Codex
or Claude), and changes neither the reviewed script nor its research. **Listen to voices** („Stimmen anhören“) on the
project page compares the voices; the key goes into the **OpenRouter key** („OpenRouter-Key“) section of the settings page.

Gemini preselects an editable voice for the expert and one for the curious conversation partner. Models and the 30
voices (`speech.GEMINI_MODELS`, `speech.GEMINI_VOICES`): see [Providers and models](PRODUCT.md#providers-and-models).

### The speech request

- The adapter uses the documented binary endpoint `POST https://openrouter.ai/api/v1/audio/speech`
  (`speech.SPEECH_ENDPOINT`) with the chosen `model`, the approved text as `input`, the selected `voice` and
  `response_format: pcm`; no chat or JSON-schema call.
- The PCM is stored, as the model specification states, as 24 kHz, 16-bit mono WAV and exported as MP3 by the FFmpeg
  assembly. OpenRouter accepts only `mp3` and `pcm` for speech
  ([OpenRouter TTS documentation](https://openrouter.ai/docs/guides/overview/multimodal/tts),
  [model description](https://openrouter.ai/google/gemini-3.8-flash-tts)).
- The OpenRouter speech call takes one voice per request, so the recording renders the speaker segments, each with
  its own Gemini voice, and assembles them in script order. Two hosts in one request are what the
  [Google route](#gemini-via-google) does.
- There is no editorial rule of 30 to 90 seconds and no forced change of speaker. Very large segments are split at
  sentence or word boundaries only to keep within the request size; every character and the speaker assignment are
  kept, and coherent monologues stay monologues.
- Text, language, voice, model and adapter version (`speech.SPEECH_VERSION`) determine the cache entry. Interrupted
  requests never land in the cache as finished audio.

### Keys, errors and limits of the check

- Key handling and redirects: see [Secrets and keys](SECURITY.md#secrets-and-keys).
- Error responses, empty audio, unexpected formats and damaged cache files are caught. A rejected request (400, 404,
  413, 422) stops with `openrouter_speech_request`; rate limits and transient errors are retried (see
  [Rate limits and transient errors](#rate-limits-and-transient-errors)).
- If the OpenRouter privacy setting (Zero Data Retention) excludes Google as a provider, the endpoint answers 404;
  the recording stops with `openrouter_privacy`, and the Studio names the setting at openrouter.ai/settings/privacy.
- The technical audio check cannot prove that every word was spoken correctly: a raw audio stream has no reliable
  word timestamps and no complete transcript check. Listening, pronunciation and possible omissions therefore stay
  part of the acceptance.

### Voice library

- **Gemini voices to compare** („Gemini-Stimmen zum Vergleichen“) lists all 30 voices. **Make missing voice samples · API** („Fehlende Hörproben erzeugen · API“) creates one short recording for each missing voice, in
  German or English according to the selected language; all voices read the same comparison text. The progress
  shows how many samples are stored.
- After an interruption, finished voices are kept; the same button continues with the missing ones and skips every
  complete recording. After a provider error, no further voices are requested automatically. New recordings use
  OpenRouter credit.
- **▶ Play** next to each finished voice plays only the stored MP3, without a model call or API key; another click
  pauses, and the player below has a timeline. Voice samples survive project switches and Studio restarts. A single
  missing voice can be created with **Make voice sample · API** („Hörprobe erzeugen · API“) next to the role
  selection. Loading the page and switching language or voice create no recordings.
- The shared library lies under `projects/voice-samples/gemini/`, excluded by the gitignore rule for `projects/`,
  with separate German and English libraries. Language, voice, model, comparison text and adapter version determine
  a recording; file checksums prevent reuse of damaged files. Matching WAV recordings already in individual projects
  are adopted without a new API call.
- Qwen voice samples are made by a script; see [Voice samples](OPERATIONS.md#voice-samples).

### Verification status

- On 2026-09-13 the German Gemini library with all 30 voices was created through the local Studio server: the
  existing Sadaltager recording came from its verified cache, the other 29 voices were generated over OpenRouter at
  the user's request. All 30 MP3 files were decoded and checked for valid durations.
- Automated tests run the real FFmpeg assembly on simulated API audio. They cover the speech call and its voices, WAV
  creation, splitting without text loss, cache reuse, API and format errors, the take check, retries after gateway
  errors and the shared rate-limit wait (`tests/test_speech.py`), loudness and pause trimming (`tests/test_audio.py`),
  unchanged scripts, separate provider choice, approvals, resuming after an API limit, voice-sample reuse without an
  API key, continuing after an error and **▶ Play** without a generation job. Qwen calls are blocked in the Gemini
  integration tests; the expression stage's text call is simulated (`tests/test_expression.py`).
- No speed comparison between Gemini and local Qwen is recorded: Gemini avoids the local GPU recording, but a
  concrete speed-up is not established (see V-19).
- A complete run with a new topic and a listening test remain the practical acceptance (see V-18); listening to the
  generated voices and episodes stays a human task.

## Expression tags

Every Gemini recording gets the stage **Expression** („Ausdruck“) before synthesis unless it is switched off (see
below) (why: D-090). The text model of the script run chooses from twelve kinds of inline tags in angle brackets and
sets them sparingly between the words, in at most about every fourth segment: for example a chuckle at a surprising
turn, a breath before a summary or a short pause before a key statement.

- Only `<short pause>`, `<long pause>`, `<breath>`, `<exhales>`, `<sigh>`, `<phew>`, `<laugh>`, `<chuckle>`,
  `<giggle>`, `<gasp>`, `<tsk>` and `<throat-clearing>` are allowed (`expression.ALLOWED_TAGS`). Google documents
  more; this selection suits a factual podcast.
- On 2026-09-29 all twelve were listened to in German over OpenRouter (`scripts/gemini-tags-test.py`, second run
  with all lines): they are performed, not read aloud, and all twelve stay allowed.

### The check

The check in `expression.py` keeps the layer strict:

- Without its tags, every segment must be word for word the text that would be spoken anyway.
- At most two tags per segment (`expression.MAX_TAGS_PER_SEGMENT`); per episode at most as many tags besides the
  pauses as a quarter of its segments, but always at least three. No tag inside a word.
- Pauses are counted apart from the other tags, at most a third of the segments (`expression.episode_pause_limit`),
  a ceiling, not a target. They go where the conversation invites one: after a question to think about, before a
  turn or a key result, after a dense stretch; the content sets the rhythm, never a schedule or a fixed pattern
  (the user: „immer organisch bleiben“) (why: D-144, prompt version `audio_expression.v3-pauses`).
- A `<long pause>` never opens a segment, because assembly pauses there anyway (why: D-094). The check removes it
  there without a correction call, and a segment left without a tag drops out of the layer
  (`expression.without_opening_pause`, prompt version `audio_expression.v2`).
- A deviating answer goes back with the objection twice (`research_patches.MAX_REJECTIONS`). If it stays invalid,
  the episode is recorded without tags, with the reason in `expression.json`. Expression is a finish, so an answer
  never stops a recording. An unreachable text model does (a used-up quota, a missing login): only where the recording
  has to place the tags itself, before any speech is paid for, and a resume places them. Recording without them
  instead would pay for every passage twice once the tags are wanted.

### Tags are part of reading the script

The tags belong to the script reading (why: D-091).

- **When:** once a script run is finished and the project records with Gemini and expression, the run's text model
  places the tags of every published episode, the episodes in parallel, each with a small call allowance of its own
  (one answer, at most two corrections). A failure there never undoes the finished script run.
- **Where:** `episodes/<episode>/expression.json`, bound to the script hash, with the spoken text they were placed on.
- **Reading:** on **Read scripts** („Skripte lesen“) the tags are marked in the text; where a segment's spoken form
  differs from the written text, they appear below it as "Spoken with expression: …" („Gesprochen mit Ausdruck: …“).
- **Placing again:** the side column offers **Place expression** („Ausdruck setzen“) or **Place expression again** („Ausdruck neu setzen“) (set
  expression again), also **For all episodes** („Für alle Folgen“); this asks the text model again.
- **Approval:** the approval on the page Vertonung carries the hash of the tags you read. If they were placed again
  afterwards, the Studio rejects the approval until the episode has been read again. A reading placed for the other
  route (with or without listener reactions) or for an earlier script counts as none, on the reading page and in the
  approval alike (`episode_audio.reading_hash`); the recording then places its own tags.
- **Recording:** it speaks exactly these tags, without a new model call; a segment whose spoken form has changed
  since is recorded without a tag. If no tags are placed yet, the recording places them itself, and the card says
  that they are then unread.
- **Unchanged:** script, transcript and approval text. A recording without expression still counts as current. To
  record without expression, clear **Place expression tags before the recording** („Ausdrucksmarken vor der Vertonung setzen“) (set expression tags before
  recording) in the audio panel of the settings page, or, in a project without workspace settings, set
  `"expression": false` in `studio/audio.json` (see [Studio settings](CONFIGURATION.md#studio-settings)).

### Listener reactions

A Google or ElevenLabs recording also gets the other host's short reactions (why: D-136, D-176; ElevenLabs speaks each
as a short turn of the other host, [ElevenLabs](#elevenlabs)): the expression stage places, from the
language's list (`expression.BACKCHANNELS`: for example `|mhm|`, `|right|`, `|aha|`), at most one reaction between
pipes inside a segment of at least 30 words (`expression.MIN_BACKCHANNEL_WORDS`), never at its start or end, and per
episode at most a quarter of its segments, at least two, counted apart from the tags
(`prompts/audio_expression_backchannels.txt`, prompt version `audio_expression.v4-pauses`). Gemini speaks the
reaction in the other voice. The check removes nothing silently: without tags and reactions the text must be word for
word the spoken one. A reading placed with reactions says so in `expression.json` (`"backchannels": true`) and is
used only for a Google or ElevenLabs recording, a reading without them only for the other routes. The approval card and the
reading show the number of reactions. The OpenRouter route gets none: whether it passes pipes through is unverified.

### Style directions

Gemini reads a written style direction in the text, such as „Sag es fröhlich:“ (say it cheerfully), aloud. The
Google route sends each role's style in its own field (see [Style and roles](#style-and-roles)). That the OpenRouter
endpoint does not pass a speaking style outside the text (`speech_metadata`) was observed on 2026-09-29; the re-test of
2026-10-06 did not run (the test asked OpenRouter for MP3, which its Gemini speech refuses), so it stays unverified.
`scripts/gemini-tags-test.py` makes short comparison recordings with and without tags for listening; with `--neu`
only the further tags from line 07 on.

## Three hosts

A project whose brief has a third host (`TopicBrief.third_host`, [Three hosts](SCRIPTS.md#three-hosts); why: D-179)
is recorded with three voices on every route:

- **Voice of host C** („Stimme Host C“) on the settings page (`AudioChoice.third_voice`) sets the third voice; on automatic, the first
  voice of `speech.THIRD_VOICES` that neither host speaks in (Qwen: Dylan, Eric, Ryan; Gemini: Charon, Algenib,
  Puck). ElevenLabs has no such default: its voices are the account's, so there the third voice is chosen, on the
  settings page or in a project's own choice (**This project's speech provider**, [A project's own speech
  choice](#a-projects-own-speech-choice)); without it the recording stops with `third_voice_required`, saving the
  own choice is refused the same way, and the recording page starts none. Without the Studio's audio choice, the
  CLI speaks the brief's `third_host.voice`.
- The setting is the workspace's, but it speaks only in a project with a third host: `speech.selected_audio` leaves
  the third voice and style out of every other project's choice, so their approvals and recordings stay current.
- A recording looks every segment's voice up by its speaker in `AudioChoice.for_hosts`, the choice with host_c
  added; approvals, run inputs and hashes keep the choice itself with its two `voices`. Report, show notes and
  README name all three voices („Stimmen: … und Dylan (Ea-nasir).“).
- Google speaks at most two of them per passage ([Passages](#passages)); its speaker name for host_c is Sam.
  ElevenLabs speaks all three in one passage, since Text to Dialogue takes up to ten voices per request (checked
  2026-10-21), and its passage rule stays as it is. Qwen and OpenRouter record segment by segment and need no
  change.
- The approval card names the third host's voice beside the two others, as the approval is bound to all of them.
- An episode is recorded with the hosts it was written for (`host_roles` in its script run's inputs, not today's
  brief). One written before the third host joined keeps two voices, needs no third one and stays current; one with
  three hosts in a project that has two again stops with `third_host_missing`. (why: D-288)
- The conversation sample ("▶ Conversation sample") stays a sample of the two hosts.

## Take checks, pauses and loudness

### Plausibility check of API takes

Every take of the Google, OpenRouter and ElevenLabs routes passes a plausibility check (`speech.take_defect`) (why:
D-095):

- A take without audible speech fails.
- Every silence over 2.5 seconds (`speech.HEALTH_SILENCE_SECONDS`) needs a pause tag in the spoken text.
- From 80 spoken characters on (`speech_takes.HEALTH_MIN_CHARACTERS`; expression tags do not count), the speaking rate
  must lie between 8 and 25 characters per second (`speech_takes.HEALTH_RATE`), measured from the first to the last
  audible sound without pauses over one second. The lower bound counts a digit as eight characters
  (`SPOKEN_CHARACTERS_PER_DIGIT`), because numbers are written short and spoken long: a turn that only lists years came
  at 5.8 written characters per second and is normal speech.
- **ElevenLabs, turn by turn** (`speech_takes.turn_defect`, since 2026-12-23): ElevenLabs returns the time of every
  turn, so a new take is also checked per turn of 80 characters or more, with the same bounds, and for a missing turn;
  a whole passage can lose a third of its text before its own rate shows it. All 10,534 such turns in the user's four
  ElevenLabs projects lie between 10.0 and 20.8 characters per second with their digits counted as spoken. A take
  cached earlier is checked as a whole only and is never dropped or bought again for a turn.
- Silence means 20 ms windows whose peak stays under -45 dBFS (`audio.SILENCE_WINDOW_SECONDS`,
  `audio.SILENCE_LEVEL`).

A failed take is requested once more (`speech_takes.checked_take`: at most two answers per passage and run). If the
second one fails too, the recording stops with `invalid_speech` and
names the segment id; finished segments stay stored, and resuming records this segment again. A cached take that
fails the check is discarded and recorded again, never reused. Qwen takes do not go through this check.

### Pause trimming

In segments with a pause tag, assembly shortens silences over 1.5 seconds to 1.2 seconds
(`audio.TRIM_ABOVE_SECONDS`, `audio.TRIM_TO_SECONDS`) (why: D-096); other segments stay as recorded. The time
removed is in `audio_report.json` (`trimmed_silence_seconds`) and per segment in `timeline.json`.

### Stray sounds at a passage's end

ElevenLabs gets the beginning of the next passage as context, and about a quarter of its takes start on it: after the
last word and a silence comes a sound of some 10 to 250 ms that breaks off hard at the end of the file, heard as the
cut-off start of a word. Assembly cuts it from ElevenLabs passages (`audio.clean_end`; why: D-297):

- It is a stray sound if it reaches the end of the file, lasts at most 0.24 seconds (`audio.STRAY_SOUND_SECONDS`) and
  follows at least 0.2 seconds of silence (`audio.STRAY_AFTER_SECONDS`). The shortest closing words after such a
  silence („Oder?“, „Wer?“) took 0.34 seconds.
- Some takes go on with the next voice breathing in, and break off in the breath or on the first sound after it
  (`audio.broken_breath`). The breath goes too: after at least 40 ms of silence, at least 60 ms below -30 dBFS followed
  by at most 0.24 seconds of louder sound, or at least 120 ms of such breath alone, up to the end of the file. A breath
  that comes to its end stays.
- Close behind the last word only a shorter sound counts: at most 0.1 seconds (`audio.ONSET_SOUND_SECONDS`) after at
  least 70 ms of silence (`audio.ONSET_AFTER_SECONDS`), up to the end of the file (`audio.broken_onset`; why: D-300). A
  final t, whose release follows its own short closure, stays.
- The cut lies 40 ms before the sound or the breath, or halfway through a shorter silence; the silence before it and the
  pause after the passage stay.
- A take that ends in the middle of any other sound keeps it and fades out over its last 20 ms.
- The takes in the cache stay as recorded. A recording made before 2026-12-29 is rid of the sounds when it is
  approved and assembled again, without new speech; the Studio does not call it outdated for that.
- `timeline.json` names the time cut per passage (`stray_end_ms`), `audio_report.json` how many passages had one
  (`stray_ends_cut`).

### Pause minimums

The three pause values are minimum pauses for the same voice, for a change of voice and at a chapter boundary
(`speech.PausePolicy`, default 250, 450 and 900 ms); a longer planned pause is kept. They are set on the
[Settings page](STUDIO.md#settings-page), and the approval card shows them under "Pauses" („Pausen“).

- Changed pauses are audible and therefore need a new audio approval.
- The default values are not stored in approvals and run inputs; only a deviating pause policy is stored there and
  changes the input hash.

### Speaking pace per language

Each language a project can speak has a pace of its own (`speech.LanguagePace` in `AudioChoice.pace`), set on the
[Settings page](STUDIO.md#settings-page) (why: D-147). The user's choice of 2026-10-07: English at 93 % and unhurried,
German as recorded.

- **speaking pace** („Sprechtempo“), 80 to 100 %: under 100 % assembly slows every recording with its pitch kept
  (FFmpeg `atempo`) before the pauses go in, so the pauses keep their length and the timeline and the chapters are
  measured on the slowed audio. `audio_report.json` names it as `tempo`. It holds on every route and never speeds a
  recording up.
- **Speak … unhurried** („… ohne Eile sprechen“), Google and ElevenLabs only: both roles' styles are sent with
  „, unhurried“ added
  (`speech.UNHURRIED`, `AudioChoice.spoken_styles`); an empty style becomes „unhurried“. The takes are new requests.
  How much slower Gemini speaks with it is not measured yet (V-28).
- A recording binds only the pace of its project's language (`AudioChoice.for_language`): a pace set for English
  leaves the approvals, run inputs and the „already recorded“ mark of German projects as they were, and the reverse.
  A language at full tempo without the calm delivery is not stored, so choices and approvals made before the pace
  existed keep their hashes.
- A changed pace of the project's language is audible and needs a new audio approval. A new tempo alone reuses the
  recorded takes from the cache and repeats only the montage; a calm delivery records anew.
- The approval card shows the project language's pace under "Pace" („Tempo“).

### Loudness

Loudness is matched with linear gain to -16 LUFS and a true-peak limiter with a ceiling of -2 dBFS
(`audio.LIMITER_CEILING_DB`) (why: D-097). `audio_report.json` records the method
(`loudness_mode: linear_gain_limiter`), the gain (`gain_db`) and the loudness and peak measured on the finished MP3
(`output_loudness`).

## Spoken forms and pronunciation

Pronunciation and voice consistency are judged in the audio pilot, supported by the project's spoken-forms table
(`studio/spoken_forms.json`), per-segment overrides and [re-rendering single segments](#re-rendering-one-segment).

On the audio page, **„Aussprache prüfen“** (check pronunciation) sits directly above the approval checkbox; the two
collapsible panels **Spoken forms and host names** („Sprechformen und Hostnamen“) and **Editorial notes** („Redaktionelle Notizen“) sit next to it in the side column. Host names and notes are part of the script work
([SCRIPTS](SCRIPTS.md#host-names-and-style-notes)).

### Pronunciation report

**„Aussprache prüfen“** lists the words a voice reads by its own rule: multi-digit numbers, abbreviations, version
and model names such as `V3.2` or `H800`, and words with foreign characters.

- The server computes the list without a model call from the published text, the spoken-forms table and the
  per-segment spoken forms, so it is ready before the first recording and should be read before the approval.
- The list describes the text actually spoken: an entry in the table makes the word disappear from it.
- After a recording, the same report is also stored in `reports/<episode>_audio.json`.

### Spoken-forms table

**Spoken forms and host names** stores one table per project, one line per entry in the form `written = spoken`
(in the UI: `geschrieben = gesprochen`).

- Every recording then gets two fields: `text` stays the reviewed script text for transcript, hash and approval;
  `spoken_text` is what the voice hears, present only where it differs from the text.
- A segment without a spoken form is therefore stored and found in the cache exactly as before spoken forms
  existed; no recording already made is paid for twice.
- A spoken form never changes the script or a script hash.

### Replacement rules

The replacement is case-exact and works on whole words.

- A hyphen, a dash and a slash separate words: the entry `KL` reaches „KL-Abweichung“, the entry `H800` also
  „H800-GPUs“.
- A dot between characters does not separate: the entry `V3` leaves „V3.2-Exp“ unchanged, the entry `1.000` leaves
  „1.000.000“ unchanged; the entries `V3.2` and `1.000.000` exist for that.
- The report splits the text by the same rule, so every reported word can be fixed with exactly one entry.
- When several entries match, the longest wins, and no replacement is replaced a second time.

### Per-segment spoken form

On the reading page, every spoken passage of a published episode with audio has its own **Spoken form** („Sprechform“) (spoken
form). The field starts with the text the table produces for this segment; saving it unchanged creates no override,
and the table keeps applying. A different text applies only to this segment and takes precedence over the table.
The overrides are stored under `spoken_overrides` in `episodes/<episode>/audio_review.yaml`, each with the segment's
script text it was made for under `spoken_override_texts` (`spoken_forms.with_override`).

- **A form is spoken only for that text** (since 2026-12-23). A revision keeps segment ids; a form made for the old
  sentence is then stale: the recording speaks the revised sentence (with the table), and the reading page and the
  approval card name the form until somebody sets it again or removes it. The finished recording lists it under
  `stale_spoken_overrides`. Before, the old form was spoken in place of the revised sentence.
- A form stored without its text (before 2026-12-23) fits while the audio decision names the current script, else it
  is stale; the next recording stores the text with it (`spoken_forms.fitting_overrides`, `bound_overrides`).

### Back-transcription

A supplementary local back-transcription to detect omissions and repetitions is prepared as a deterministic
comparison (`transcription_check.py`) but not connected to any recognizer (see [Roadmap](PRODUCT.md#roadmap)). It
does not guarantee error-free pronunciation; its findings are a reason to listen to a segment, never a verdict, and
it never blocks.

## Re-rendering one segment

**Re-render only this segment** („Nur diesen Abschnitt neu rendern“) sends the job with the flag `rerender` instead
of a new approval:

- The Studio checks by the same rule as the recording whether a stored approval exists for exactly this script hash
  with the chosen provider and voices; otherwise it rejects the job with a pointer to the audio page
  (`audio_approval_required`).
- Script hash, reading view, job and audio choice are checked against the displayed state, as with every recording;
  for Gemini with expression also the tags you read (the hash of `expression.json`). If the expression was placed
  again since you read it, the Studio rejects the re-render and asks you to read and approve again.
- The run renders only the changed segment again; all others come from the cache. With Gemini through Google that is
  the whole passage containing the segment: its other turns are spoken anew too and may sound different. On
  ElevenLabs the passage before or after it may be recorded again too, since 100 characters of each neighbour are in
  a passage's key, so one re-render costs up to three paid passages.
- The run's approval receipt names the stored approval, not a new decision.
- The deviations then appear in the export report and in the show notes.

## Parallel recording and queue

With the [parallel mode](STUDIO.md#sequential-or-parallel) selected, Gemini audio starts every approved episode at
once as its own job, at most 30 at the same time across the Studio (`execution.MAX_PARALLEL`) (why: D-092); each
episode still needs its own script approval. In sequential mode, one recording per project runs at a time; Qwen always
records one at a time. Within an episode, the segments (OpenRouter) or passages (Google) are requested one after
another. Parallel recordings share the Gemini cache with a lock per segment or passage, so no cache entry is generated
twice. The rate-limit rules of the Google route: see [Keys, errors and limits](#keys-errors-and-limits).

ElevenLabs records at most three episodes at once across all projects (`execution.MAX_ELEVENLABS_RECORDINGS`, the Starter
plan's limit of requests at a time; a larger plan can raise the constant) (why: D-188), counted on the job's `provider`.
Beyond the plan's limit more recordings deliver less, because a 429 pauses all of them together: ten at once made 3.8
takes a minute on 2026-11-06, three at once 7 to 8.8.

Recordings that an earlier Studio left running count in every limit until they end (`Studio.note_earlier_workers`).

### Rate limits and transient errors

- When the provider reports a request limit (HTTP 429), all running recordings wait together, also across projects
  (`projects/.gemini_throttle.json`, kept under a file lock by `speech.shared_throttle`) (why: D-093): as long as
  the provider asks with `Retry-After`, otherwise 5, 10, 20, 40 and twice 60 seconds (`speech.RATE_LIMIT_RETRIES`).
  A 429 in one project therefore also slows the parallel recordings and voice samples of the others. Only after
  about three minutes without success does the episode stop.
- A gateway or overload answer (502, 503, 504), a broken transfer or a reset connection is requested twice more,
  after 3 and 6 seconds (`speech.TRANSIENT_RETRIES`, `speech.TRANSIENT_BACKOFF_SECONDS`, `speech.TRANSIENT_CODES`),
  before the episode stops (why: D-098). A connection error that persists stops with `openrouter_connection`.
- When an error persists, the recording stops; finished segments stay stored, and the user resumes the run
  explicitly.
- ElevenLabs waits on its own file, `projects/.elevenlabs_throttle.json`, so its 429s never slow Gemini
  ([ElevenLabs](#elevenlabs)).

### Queue

- An approval for which no place is free (all places taken, or a text job of the project is running) is not refused
  but queued (`studio/audio_queue.json`). So is **Resume** („Fortsetzen“) on a stopped ElevenLabs recording while all three of its
  places are taken, also with "Resume all {n}" („Alle {n} fortsetzen“); its card then says which place it waits for.
- The Studio's scheduler starts queued episodes in the order of their approvals as soon as a place is free and the
  key of the project's route (Google or OpenRouter) is present; after a restart, an episode otherwise shows "waiting for the Google key" („wartet auf den Google-Key“) or "waiting for the OpenRouter key" („wartet auf den OpenRouter-Key“).
- Before starting, the scheduler checks script, reading view, voices and expression again; if something has
  changed, the episode stays in the queue with the reason.
- An approval binds the brief without its operational fields but with Qwen's sound fields (`storage.approval_hash`,
  checked by `storage.approves_brief`), so limits saved on the settings page meanwhile do not refuse it. An approval
  queued before 2026-12-23 holds the whole hash and still counts; the Studio rebinds it at its start.
- A queued row holds its episode's approval: **Remove** („Entfernen“) on a row or on the episode's card, and **Remove all** („Alle entfernen“) (asked first), drop it, and the episode has to be approved again.
- **Hold the queue** („Warteschlange anhalten“) keeps every row and its approval, and nothing starts from it until
  **Resume the queue** („Warteschlange fortsetzen“); a new approval joins it instead of starting, even with a place
  free, while "Resume" on a stopped recording is not held. Running recordings finish. The hold lives in
  `studio/audio_queue_hold.json` and survives a restart. Each row moves one place up or down with **↑** and **↓**,
  so the next free place goes to the episode wanted first (route `audio_queue` with `hold`, `all` or `move`, why:
  D-195). The page shows these controls only when the server names `audio_queue_controls` among its capabilities:
  the page is read from disk on every load, and a server started before them took a move for a removal.
- The page Vertonung shows the queue with **Remove** and **Approve {n} read episodes** („{n} gelesene Folgen freigeben“), beside **Read the scripts first** („Zuerst die Skripte lesen“): one checkmark, never
  preset, confirms that all listed scripts, including their expression, have been read, and approves them in one
  step. As many start at once as places are free; the rest is queued. It covers every episode without a current
  recording, the never voiced ones too.
- **Assemble {n} episodes again with music** („{n} Folgen mit Musik neu zusammensetzen“), above it, covers only the
  recorded episodes whose changes are montage-only: the music and, since 2026-11-14, a missing AI marking (stale
  reasons `music` and `ai_marking` alone, `musicOnlyRecordings`; D-231): their takes and the tags they spoke come from
  the cache, so no new speech is sent. Its own checkmark, never preset, approves them again; they start or
  queue as above. Why a second button: on 2026-11-08 the first would also have recorded Asimov v2's 16 episodes never
  voiced, about 175,000 ElevenLabs credits, when only the music was to be added (D-193).
- The Studio must stay open for this.

### Locks and stopping

- The project lock prevents changes by other CLI jobs during a recording; the same episode is also locked against a
  double start (`episode_busy`).
- An episode's stop button ends only its own process. Closing the browser or stopping the server: see
  [Stopping and resuming](STUDIO.md#stopping-and-resuming).

## Exports and listening sheet

Each recording run writes its export to `exports/<episode>/<run_id>/`:

| File | Content |
| --- | --- |
| `audio.mp3` | The episode with embedded chapters (ID3v2.3) and the [AI marking](#ai-marking) in its tags |
| `chapters.json` | Chapters measured at assembly, and those read back from the MP3 (`embedded`) |
| `timeline.json` | Start, speech end, end, pause, trimmed silence and cut stray sound of every segment; for a Google recording of every passage, with its `segment_ids` and `speaker_ids` (`schema_version` 1.1) |
| `audio_report.json` | Duration, format, loudness and pause data; `speech_quality_verified: false`; `ai_marking` (the tags written) and `ai_marking_embedded` (whether ffprobe reads all of them back from the MP3) |
| `transcript.md` | The approved text with host labels, in script order |
| `README.md` | Link to the MP3 with its duration, the voices and any deviating spoken forms |
| `playlist.m3u` | The MP3 |
| `show_notes.md` | Chapters with timestamps from the measured assembly, the voices, and pronunciation notes for segments with a deviating spoken form; ends with the transparency note |
| `listening_sheet.md` | The listening sheet, see below; ends with the transparency note |
| `publish/` | The companion kit, written later on request ("Companion material" („Begleitmaterial“), `pla publish-kit`; why: D-139): `description_short.txt`, `description.txt` (at most 4,000 characters: the description, chapters as `00:00 Title`, as many sources as fit, and the transparency note), `sources.md` with every source, and `kit.json` bound to the script hash and this recording (`publish_kit.KIT_VERSION`, `publish_kit.v2`). Without a recording the kit lies in `episodes/<episode>/publish/`, chapters without times. |

The whole podcast gets a companion kit of its own in `publish/` of the project, written on request ("Companion kit for the podcast" („Begleitmaterial für den Podcast“), `pla publish-kit --podcast`; why: D-165):

| File | Content |
| --- | --- |
| `description_spotify.txt` | The podcast description for Spotify for Creators, at most 600 characters (`publish_kit.SPOTIFY_SHOW_LIMIT`): two to four sentences from 200 characters up to what the AI notice leaves, then the AI notice that names the podcast's scripts (D-194) |
| `description.txt` | The podcast description for Apple Podcasts (400 to 1,500 characters; Apple takes 4,000), then the transparency note and an AI notice that names the podcast's scripts |
| `sources.md` | Every source of the series once, in the order of first use, each with the episodes that use it („(in Folge 01, Folge 03)“) |
| `transcript.md` | The approved text of every published episode in script order with the hosts' labels, as each recording's `transcript.md` has it, under „## Folge 01: Title“ and „### 00:00 Chapter“ with the chapter's measured start; an episode without a recording of its current script says so once and has chapters without times; ends with the transparency note |
| `kit.json` | `publish_kit.PODCAST_KIT_VERSION` (`podcast_kit.v2`; a `v1` kit shows as outdated until it is rebuilt), the length of both descriptions against their limits, per episode the script hash, the script run and the recording it covers, the sources, the idea sources left out and the files' hashes |
| `descriptions.json` | The two descriptions with the hash of their prompt, reused by a rebuild |

- One call of the newest script run's text model writes the two descriptions from what each episode is planned to
  cover (title, central question, role in the series) and its chapter titles, not from the transcripts; the checks are
  the episode kit's (length, language, no addresses, ids, Markdown, timestamps or exclamation marks), corrected at
  most twice. Its calls lie in `studio/publish_kit/podcast/`.
- The transcript and the sources are built from the published scripts, their recordings and their script runs, never
  by a model; one work two episodes cite under two copies is one source (the research's `work_id`, else the same
  title). Idea sources and local file paths never appear.
- The kit covers every episode with a published script, also one not recorded yet. It counts as current while every
  episode's script and latest recording are the ones it covers; after a new recording or script it is outdated, not
  shown and not zipped until it is rebuilt ("Rebuild" („Neu zusammenstellen“)), which reuses the descriptions without a model call
  while no episode's plan or chapter titles changed.

An episode recorded in parts before 2026-10-04 has the first five files once per part in `part_01/`, `part_02/` and so
on; the other four cover all parts. The run also writes `reports/<episode>_audio.json`,
`episodes/<episode>/audio_latest.json` (status `awaiting_listening_review`, pronunciation report, spoken-form
overrides, chapters, and `parts` with the one MP3) and `pronunciation.json` in the run folder.

### What speech was billed

A recording through an API counts every answer the provider gave, since each is billed: also one the
[plausibility check](#plausibility-check-of-api-takes) refused, one without audio and one cut on the way. The rows lie
in `runs/<run_id>/synthesis/<chapter>/speech_usage.json` and are written at once, so a stopped and resumed recording
keeps them (`speech_takes.SpeechUsage`). `audio_latest.json` and `reports/<episode>_audio.json` hold:

- `speech_usage`: `requests`, `refused` (part of the requests, not kept), `characters` sent, `seconds` of audio and
  `credits` (ElevenLabs' `character-cost`; null on the Gemini routes, which name no price). A recording assembled from
  the cache has 0 requests. A recording made before 2026-12-23 has no `speech_usage`.
- `takes_credits`: what the takes in the recording cost when they were made, from their cache records; the Studio reads
  it for older ElevenLabs recordings too (`speech_takes.recording_view`).

Voice samples are not counted, and no money limit covers speech.

The export never publishes anything (see [Source rights and privacy](SECURITY.md#source-rights-and-privacy)). The
technical reports do not claim a passed listening review: pronunciation, naturalness and voice consistency are
judged from the MP3. Downloads of single episodes or the whole podcast as a ZIP: see [Downloads](STUDIO.md#downloads).

### Language of the exports

The fixed words of the export (the README, the transcript's notice, the show notes, the listening sheet, the companion
kit, the MP3's comment and the transparency note) are in the project's content language (`language` in the
[Project brief](CONFIGURATION.md#project-brief)), never in the Studio's interface language (why: D-153). German and
English have their own words (`content_text.py`); any other language reads German. A German project's export is the
same byte for byte as before 2026-10-07, apart from the transparency note. Which other files follow the content
language: [Languages](ARCHITECTURE.md#languages).

### AI marking

Every exported MP3 says in its own tags that it was made with AI (why: D-154), written by FFmpeg at encoding
(`audio.marking_args`, `audio.ai_marking`):

| Tag | Value |
| --- | --- |
| `title` | The episode title, as before |
| `comment` | An episode: „KI-generiert: Skript von einem Sprachmodell geschrieben, Sprache mit synthetischen Stimmen erzeugt.“ or "AI-generated: script written by a language model, speech made with synthetic voices."; a technical probe and a voice preview name the synthetic voices only („KI-generiert: Sprache mit synthetischen Stimmen erzeugt.“ or "AI-generated: speech made with synthetic voices.") |
| `DIGITAL_SOURCE_TYPE` | `http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia` (the IPTC digital source type for media a trained model generated) |
| `AI_GENERATED` | `true` |

- The tags stand in every episode MP3, every audio probe (`pla audio-probe`), the samples of the Gemini
  [voice library](#voice-library) and the Google [conversation samples](#style-and-roles); a sample's comment is in
  the language of the sample.
- FFmpeg 9 writes `comment` as a TXXX frame named "comment", not as a COMM frame, like the other two keys; a player that
  reads only COMM shows no comment (V-42). `audio_report.json` records the tags written (`ai_marking`) and whether
  all of them were read back from the MP3 (`ai_marking_embedded`). Whether podcast platforms keep the tags after an
  upload is open (V-41).
- `show_notes.md`, `listening_sheet.md`, the companion kit's `description.txt` and the podcast kit's
  `description.txt` and `transcript.md` end with a transparency note:
  the heading „Transparenzhinweis“ or "Transparency note", the source-bound synthesis note of the
  [Roadmap](PRODUCT.md#roadmap) („Dieser Output ist eine quellengebundene Synthese. …“ or "This output is a
  source-bound synthesis. …") and an AI notice („KI-Hinweis: Das Skript dieser Folge wurde von einem Sprachmodell
  geschrieben und wird von synthetischen Stimmen gesprochen.“ or "AI notice: the script of this episode was written by
  a language model and is spoken by synthetic voices."). The kit's description carries the note and the AI notice
  without the heading. The podcast kit's AI notice names the podcast's scripts („KI-Hinweis: Die Skripte dieses
  Podcasts wurden von einem Sprachmodell geschrieben …“ or "AI notice: the scripts of this podcast were written by a
  language model …").
- The companion kit counts the note against its 4,000 characters and never cuts it: sources give way first, and when
  the description, the chapters and the note alone do not fit, the kit stops with `description_too_long`. A kit made
  before the note (`publish_kit.v1`) is not shown on the recording page and not put into the ZIP until it is rebuilt
  ("Rebuild" or `pla publish-kit`); the rebuild reuses its saved descriptions without a model call
  (`publish_kit.DESCRIPTIONS_VERSION` stays `publish_kit.v1`).
- The audio itself carries no spoken disclosure; that stays an open option, since it would change approved audio.
  Whether note and tags satisfy the EU AI Act's Art. 50 for an intended use is not checked legally (V-43).

### Listening review

After listening, you enter the **Listening review** („Hörprüfung“) with **Record the listening review** („Hörprüfung eintragen“) (enter listening
review).

- `listening_sheet.md` lies in the export next to the MP3 and has columns for unclear points, lost attention and
  pronunciation. For an episode recorded in parts before 2026-10-04, each part's times start at 0:00, so the sheet
  names the part of every row in a column of its own.
- Only a human sets the listening review; no program step does. It is stored as `human_listening_reviewed` with
  `listening_note` in `episodes/<episode>/audio_review.yaml`; publishing a new recording of the episode clears an
  earlier listening review and its note.
- The listening review and the per-segment spoken form can be entered while other episodes are being recorded. Only
  while the same episode is being recorded does the Studio refuse the entry (`episode_busy`); it goes through once
  that recording has finished or has been stopped.
