---
title: Gotchas
doc_type: gotchas
status: current
last_reviewed: 2026-12-29
---

# Gotchas

Traps that cost time: what you see, why, and what to do. ✓ = handled in the repo, ⚠ = watch out. Behaviour is in the
stage docs, unknowns in the verification list of the [MVP acceptance plan](specs/2026-09-10-mvp-acceptance-plan.md#verification-list).

## Setup and update

- ✓ **After a code update the Studio still behaves the old way, and a browser reload does not help:** the server, its
  scheduler and running workers keep the code they started with; only `app.js` is reloaded. Click
  **Restart as soon as nothing is running** („Neu starten, sobald nichts läuft“); the banner "The Studio has new code" („Das Studio hat neuen Code“) says so
  (`studio.py`). ([Restart after an update](STUDIO.md#restart-after-an-update))
- ⚠ **`pip install -e .` fails on Windows because `.venv\Scripts\pla.exe` cannot be replaced:** Windows locks an
  executable while a process runs it (a CLI run in another window, a Studio started with `pla.exe studio`). Stop every
  `pla` process first; `Podcast-Studio.cmd` starts the Studio through `python.exe -m podcast_automate`.
  ([Update the Studio](OPERATIONS.md#update-the-studio))
- ⚠ **`ffmpeg` is "not found" in a new PowerShell window:** `scripts/setup-ffmpeg.ps1` installs into `tools/ffmpeg/bin`
  without changing the system `PATH`. Run the two `PATH` lines in each window; `pla` and the Studio add
  `tools/ffmpeg/bin` themselves (`platforms.configure_path`). ([FFmpeg](OPERATIONS.md#ffmpeg))
- ⚠ **After a fresh checkout, audio assembly fails because FFmpeg is missing:** `tools/ffmpeg/` is git-ignored. Run
  `scripts/setup-ffmpeg.ps1` again. ([FFmpeg](OPERATIONS.md#ffmpeg))
- ⚠ **`setup-ffmpeg.ps1` fails with "running scripts is disabled on this system":** Windows 11's default execution
  policy runs no PowerShell script. Start it as `powershell -NoProfile -ExecutionPolicy Bypass -File
  .\scripts\setup-ffmpeg.ps1`, which allows this one call and leaves the policy as it is (the same for
  `setup-qwen.ps1`). ([FFmpeg](OPERATIONS.md#ffmpeg))
- ✓ **Setup stops with "The existing .venv does not belong to this system …" (or "The existing .venv-tts belongs to
  another system …"):** virtual
  environments copied from another computer are system-specific. Do not copy them; set them up on the new machine
  (`scripts/setup.sh` and `scripts/setup-qwen.py` detect the copy). ([Move to another computer](OPERATIONS.md#move-to-another-computer))
- ⚠ **An old running job fails or misbehaves after a move to another computer:** runs contain absolute paths and
  approvals bound to their inputs. Run `setup-qwen.py --project …` or `setup-qwen.ps1 -ProjectDir …` again and approve
  a new audio run instead of resuming. ([Move to another computer](OPERATIONS.md#move-to-another-computer))
- ⚠ **A running Lemonade server does not offer Qwen3-TTS:** Lemonade 10.6.0 has only Kokoro as TTS backend. Use
  `scripts/setup-qwen.ps1`, which installs the application's own Qwen worker in `.venv-tts`.
  ([Set up local Qwen on Windows](OPERATIONS.md#set-up-local-qwen-on-windows))

## Subscriptions and providers

- ⚠ **A field typed `dict[...]` in a contract a model answers with breaks `test_setup_schema`:** the strict schema
  (`openrouter.strict_schema`, [Strict schema](ARCHITECTURE.md#text-provider-adapters)) needs named properties on
  every object, and a free-keyed dict gives `propertyNames` and an open object. `BriefProposal` carries a whole
  `AudioChoice` and `TextChoice`, so their fields count too. Give such a field fixed keys with a `TypedDict`, as
  `HostVoices` and `speech.LanguagePaces` do.
- ✓ **The Studio, started by double-click, reports „Codex wurde nicht gefunden“ (`codex_missing`) although `codex`
  works in a terminal:** Explorer does not inherit the `PATH` of a shell or IDE. The Studio also looks in
  `~/.local/bin/codex.exe` and the newest OpenAI extension of VS Code or VS Code Insiders (`codex.py`); otherwise set
  `runtime.codex_executable`, then "Check connections" („Verbindungen prüfen“) and "Resume" („Fortsetzen“). ([Where the CLIs are found](OPERATIONS.md#where-the-clis-are-found))
- ✓ **Claude Code is installed through npm, but its program is missing (`unsupported_claude_launcher`):** `claude` on
  `PATH` is an npm `.cmd` or `.ps1` shim, and `node_modules/@anthropic-ai/claude-code` beside it holds neither
  `bin/claude.exe` (the current package) nor `cli.js` with `node` on `PATH` (older ones). Install it again with
  `npm install -g @anthropic-ai/claude-code`, or natively; the adapter starts the package's own program, never
  `cmd.exe` (`claude_code.py`). Until 2026-12-23 it knew only `cli.js`, so every current npm install stopped here.
  ([Claude Code](OPERATIONS.md#claude-code))
- ✓ **An `ANTHROPIC_API_KEY` or OpenAI key in your environment would bill an API account instead of the
  subscription:** such variables take precedence over the subscription login; in `claude -p` mode
  `ANTHROPIC_API_KEY` outranks even an active claude.ai login (V-29). Nothing to do for subscription calls:
  `codex.subscription_environment` removes them from every subscription CLI call. Only Claude on the API key
  (`claude_api`) uses `ANTHROPIC_API_KEY`, and only when you chose it. ([Subscription logins](SECURITY.md#subscription-logins))
- ⚠ **The cost a `claude_api` run counts differs from the Anthropic Console bill:** the application counts Claude
  Code's own `total_cost_usd`, an estimate at API prices, not the invoice; web-search fees, prompt caching and long
  context may be priced differently (V-30). The Console is authoritative; leave headroom in the money limit.
  ([Money limit](BUSINESS_LOGIC.md#money-limit))
- ⚠ **A saved OpenRouter run now stops with `cost_limit_required` (Kostengrenze fehlt) at its next billed call:**
  since 2026-10-07 every run billed to a key needs a money limit, and runs started before have none. Set one in the
  stop card, with `pla approve <project> --run-id <run_id> --cost-usd N` or on the settings page; finished work stays.
  ([Money limit](BUSINESS_LOGIC.md#money-limit))
- ⚠ **The first Claude call after a window runs out fails and is charged:** Claude reports no quota in advance; the
  block is noted only after the first refusal. Under "Automatic" („Automatisch“) Codex takes over; a fixed Claude job pauses.
  ([Quota](BUSINESS_LOGIC.md#quota-what-counts-as-limit-reached))
- ✓ **„Kein Abo hat gerade Kontingent“ although you bought Claude extra usage:** a stored Claude block from a reported
  weekly or 5-hour limit is respected. Turn on "Extra usage bought: ignore saved Claude blocks" („Zusatzkontingent gekauft: gespeicherte Claude-Sperren übergehen“) on the
  settings page (`subscriptions.claude_extra_usage`). ([Settings page](STUDIO.md#settings-page))
- ⚠ **A call ends with `claude_budget_cap`, although `--max-budget-usd` did not stop its first model turn:** the CLI
  applies the cost cap (`claude_code.MAX_BUDGET_USD`, 12) only after the first model turn, so it is no hard per-call
  cap. The answer is not accepted (`claude_code.py`); check the scope of the call. On the API key that money is spent.
- ✓ **`invalid_output_schema`: „Das Antwortschema ist zu groß für die Claude-Code-Befehlszeile“:** Windows allows
  32,767 characters per command line, and the escaped schema is longer. A new login does not help; the adapter refuses
  the call before start (`claude_code.MAX_SCHEMA_CHARS`), and only a smaller schema in code fixes it.
  ([Claude Code adapter](ARCHITECTURE.md#claude-code))
- ✓ **Claude calls lose the subscription login when run with `--bare`:** `--bare` disables the subscription login
  entirely (API key only). The adapter isolates calls with `--setting-sources ""` and a fixed `--system-prompt`
  instead (`claude_code.py`).
- ✓ **A script run stops with `openrouter_truncated`:** `--max-output-tokens` (default 32,768) or the model's own
  output limit is too small for a full episode. Start a new `script` run with a higher `--max-output-tokens` or another
  model; a cut answer is never accepted (`openrouter.py`). ([OpenRouter for a script run](SCRIPTS.md#openrouter-for-a-script-run))
- ⚠ **`metadata.json` of an OpenRouter call shows no cost:** OpenRouter reported none. Treat the cost as unknown, not
  as free, and check OpenRouter's billing.

## Studio

- ✓ **After a Studio restart OpenRouter jobs stop for a missing key, and queued Gemini episodes show "waiting for the OpenRouter key" („wartet auf den OpenRouter-Key“):** the system has no credential store, or it refused the key, so a key entered in the Studio lived
  only in the old server's memory (D-167). Enter it again on the settings page, or start the server with
  `OPENROUTER_API_KEY` set; the page says so (`studio.py`). The same holds for jobs
  with Claude on the API key and the Anthropic key (`ANTHROPIC_API_KEY`), and for runs that search through Perplexity
  and the Perplexity key (`PERPLEXITY_API_KEY`).
  ([OpenRouter key in the Studio](SECURITY.md#openrouter-key-in-the-studio))
- ⚠ **After the first save on the settings page, a project's own text model, audio or limits seem ignored:** once
  `projects/.studio-settings.json` exists, its sections replace every project's `studio/*.json`, `research_limits` and
  `runtime.text_timeout_seconds`; the first save takes the values of the most recently changed project. Change them on
  the settings page. ([Studio settings](CONFIGURATION.md#studio-settings))
- ⚠ **The header shows "No connection" („Keine Verbindung“) and the run indicator stops pulsing:** the Studio server has not answered
  polls for more than 30 seconds. Wait; this is no evidence that the model call crashed.
  ([Times and connection](STUDIO.md#times-and-connection))
- ⚠ **Live output keeps arriving, but no readable text appears for a minute or more:** the model may be in an output
  loop; hidden JSON fields do not count as content. The Studio points it out; an active connection is no proof of
  progress, so stop and resume if it persists. ([Live output](STUDIO.md#live-output))
- ✓ **A resting run can no longer be resumed after you edited host names, the brief, voices, editorial notes or
  spoken forms:** content inputs are bound to the run by hash. The Studio warns before saving; start a new run.
  ([Runs, resume and input binding](BUSINESS_LOGIC.md#runs-resume-and-input-binding))
- ⚠ **The Studio stays German although the browser asks for English:** a workspace that had projects before the
  interface language existed keeps German until you choose (`.studio/ui.json`, `studio_text.setting`). Set the
  interface language to English or automatic. ([Interface language](CONFIGURATION.md#interface-language))
- ⚠ **An English Studio shows a stop reason, a review objection or a `pla status` line in German:** the pipeline's
  messages are also model input, receipts or hashed, so they are never translated; the Studio marks their language.
  ([Languages](ARCHITECTURE.md#languages))
- ⚠ **Exports of an English project come out in English in a German Studio, and the other way round:** exports
  follow the project's content language (`language` in `project.yaml`), not the interface language.
  ([Languages](ARCHITECTURE.md#languages))
- ⚠ **A run past call 999 shows an old call as its current one:** `calls/call_1000` sorts before `call_101` by name.
  Never sort `calls/call_*` by name; use `call_folders.numbered`.
  ([Per-call records](ARCHITECTURE.md#per-call-records))
- ⚠ **`studio_settings` cannot use `storage.read_text`:** `storage` imports `studio_settings`, so the settings module
  has its own retrying `read_text`.
- ⚠ **Closing a pipe that another thread writes into blocks:** the close waits until that write ends. Stop the child
  process first, then close its pipes (`process.stop_process_tree`).
- ⚠ **A lone surrogate in a model answer breaks a run later:** pydantic accepts it, but `json.dump`, `write_text` and
  `digest` then fail. Provider text goes through `call_activity.whole_text`, which joins split halves and turns a
  lone one into U+FFFD. ([Text provider adapters](ARCHITECTURE.md#text-provider-adapters))

## Research

- ✓ **A run from an older version still shows "Scope of the sub-questions unsettled" („Zuschnitt der Teilfragen ungeklärt“) (`question_scope_unresolved`):**
  that stop no longer exists; the scope check now decides in its second pass. Press "Resume" or "Resume with fresh attempts" („Mit neuen Anläufen fortsetzen“) (`studio_allowances.RESEARCH_FRESH_CODES`). ([Scope check](RESEARCH.md#scope-check))
- ✓ **The gap probe reports `no_hits` although an English source answers a gap of a German project:** the probe is a
  term-overlap search and cannot cross languages. New dossiers carry `gap_terms` in the source language, and the Jev
  probe finds such passages (`research_gap_probe.py`, `jev.py`); a dossier written before `gap_terms` needs a new
  research run. ([Gap probe](RESEARCH.md#gap-probe))
- ✓ **A source appears with empty content, for example Springer's „Client Challenge“:** the server returned a bot
  challenge page instead of the document. It is treated as blocked, and the import looks for a free copy (OpenAlex,
  Unpaywall, Semantic Scholar, Europe PMC, CORE), or you upload the work under "Missing works" („Fehlende Werke“) (`sources.py`).
  ([Blocked downloads](RESEARCH.md#blocked-downloads-free-copies-and-open-archives))
- ⚠ **CORE stops finding copies during the day:** all runs share one daily allowance (`PLA_CORE_DAILY_LIMIT`, default
  1000, counted per UTC day in `~/.podcast-automate/core_usage.json`). Wait for the next UTC day or raise the limit.
  ([Environment variables](CONFIGURATION.md#environment-variables))
- ⚠ **Unpaywall and CORE are never consulted:** no address is given under "Contact address for Unpaywall" („Kontaktadresse für Unpaywall“) on the
  settings page nor set as `PLA_UNPAYWALL_EMAIL`, or no CORE key is stored under "CORE key" („CORE-Key“) nor set as
  `PLA_CORE_API_KEY`, or a variable was set without restarting the Studio. Give both in the Studio, or set the
  variables and restart the Studio. Until 2026-11-03 Unpaywall had only the variable, and no Studio run here asked it.
  ([Environment variables](CONFIGURATION.md#environment-variables))
- ⚠ **OpenAlex finds no free copy for a work without a DOI:** without an API key OpenAlex grants every network address
  1,000 credits a day (reset at midnight UTC). A title search costs 10 and fails with HTTP 429 once they are spent; a
  lookup by DOI costs nothing and keeps working. Anything else on the same network that searches OpenAlex, such as an
  eval script, spends the same budget (seen 2026-11-03).
- ⚠ **A source fails as unreadable with "pages without a text layer":** it is a scanned PDF, and OCR never starts
  automatically. Supply a readable version as a `seed_urls` entry of a new research run, or upload the work under
  "Missing works". ([Download and import limits](RESEARCH.md#download-and-import-limits))
- ⚠ **A trial project stops at 110 calls although the settings page allows more:** a trial keeps each limit at the
  lower of the settings and its trial value (`storage.load_project`), so the settings page never lifts it. Raise the
  limit for the one run in its stop card or with `pla approve`. ([Trial project](BUSINESS_LOGIC.md#trial-project))
- ⚠ **A stopped research run fails on resume with `invalid_research_checkpoint` after a research prompt was edited:**
  stored receipts are bound to the exact prompt text (`research_patches.cached_call`), so a changed plan, reader or
  review prompt breaks every run that replays such a call. Add a rule as a new prompt generation
  (`question_synthesis.PROMPT_GENERATION`, gated as `question_answering.STORY_GENERATION` is) instead of editing the
  text in place. ([Story rules](RESEARCH.md#story-rules-prompt-generation-4))
- ✓ **A research run stops on a text-call timeout:** the call time limit (`runtime.text_timeout_seconds`, default
  1800) is too low for the call. Raise it on the settings page, or in `project.yaml` without workspace settings, and
  resume the same run; it does not bind the run (`storage.bound_brief`). ([Time limits and stalls](RESEARCH.md#time-limits-and-stalls))
- ⚠ **After a parser update (`sources.EXTRACTION_VERSION`) a run's sources still read as before:** a run with a
  question ledger keeps its old extraction, since the ledger binds its sources by their text (D-213). To read them with
  the new parser, start a new research run; `--reuse-sources` refuses sources of an older parser version. A
  starting library keeps documents of older parsers; one that the new search picks is read again from its raw file (D-278).
  ([Resuming interrupted and older runs](RESEARCH.md#resuming-interrupted-and-older-runs))
- ⚠ **A new way of starting a working pass on a sub-question:** `pass_web_start` is set only where a pass begins (a
  reopening, an advisor's or editor's attempt, a revalidation); a new path that starts a pass must set it too, or the
  answer lock counts the searches of the earlier pass (D-215). It also sets `extra_steps`: 0 where `step` returns to
  0, the used `step` for a new attempt, or the pass gets the steps the earlier ones left over (D-268).
- ⚠ **A server error escapes the source import:** `http.client`'s exceptions (`BadStatusLine`, `IncompleteRead`,
  `HTTPException`) are no `OSError`, and urllib wraps only connect and send failures in `URLError`, not the errors of
  `getresponse()`; a raw timeout therefore means the request was sent. `zipfile` raises `zlib.error`, `RuntimeError`
  and `NotImplementedError`, and `HTMLParser` gives `None` for an attribute without a value. Catch them as a failed
  source (D-218).
- ⚠ **A short download looks complete:** `HTTPResponse.read(n)` blocks until `n` bytes arrive and does not raise when
  the body falls short of `Content-Length`; read with `read1` and compare the sizes (`sources.py`).

## Scripts

- ✓ **A script run from before 2026-11-01 stops on resume with `writer_retired`:** the writing prompt, its teaching
  design, narration review and polishing no longer exist (D-184), so the two traps of their checkpoints (drafts
  rewritten after the listenability change of 2026-10-06, a run without the narration stage of 2026-10-23) are gone
  with them. A run begun with those stages moves onto the story agent's stages on resume while it has written
  nothing after its outline (`scripting.retire_prompt_stages`); one that has written an episode stops. Its published
  episodes stay readable and recordable; write further episodes from its approved outline, or start a new
  `pla script` run. ([Runs begun before D-184](SCRIPTS.md#runs-begun-before-d-184))
- ✓ **Publishing a new table of contents stops with `episodes_locked`:** a file in an earlier series' episode folder is
  open (for example during a recording), so the folder cannot move to `episodes/archive/`. Close or finish what holds
  it, then resume (`script_artifacts.py`). ([Earlier series](SCRIPTS.md#earlier-series))
- ⚠ **Edits in `episodes/<ep>/script.md` have no effect or disappear:** `script.md` is a generated reading view;
  `script.yaml` is the canonical text. Edit `script.yaml`; `resume` detects the change instead of overwriting it, and
  the changed text needs a new subject review. ([Canonical script](SCRIPTS.md#canonical-script))
- ✓ **Resuming a stopped review or correction stops again at the same place:** verdicts and spent attempts are saved,
  and a resume buys no new attempts. Use "Resume with fresh attempts" or `pla approve <project> --fresh-attempts`
  (`run_budget.py`). A correction loop that keeps no rejections, whose stop message ends with „die abgewiesenen
  Antworten liegen bei den Aufrufen“, asks anew on every resume. ([Rejected answers](SCRIPTS.md#rejected-answers),
  [Stopping and resuming](STUDIO.md#stopping-and-resuming))
- ⚠ **The series review of a large series fails or blocks:** all final texts are passed in full, without truncation,
  and can exceed a provider's context limit. Choose a model with a larger context or review a smaller series.
  ([Scope and limits of the series review](SCRIPTS.md#scope-and-limits-of-the-series-review))
- ✓ **`pla resume` after `pla series-review` continues the script run, and `pla resume --run-id <review run>` fails
  with `invalid_run`:** a review run is not resumable, and `runs/latest.json` keeps pointing at the last pipeline run.
  View it with `pla status <project> --run-id <id>`; start a new `pla series-review` for a new verdict (`cli.py`).
  ([Standalone `pla series-review`](SCRIPTS.md#standalone-pla-series-review))
- ✓ **On Windows the story agent's critique arrives garbled or empty:** a Python script printing into a pipe uses
  the console code page (cp1252). Umlauts turn into other bytes, and a name like „Doliński“ breaks the print. The
  agent's commands (`check.py`, `critique.py`, `search.py`, `read.py`) set their output to UTF-8 since 2026-11-01
  (`story_agent.COMMAND_SCRIPT`). A test that reads a subprocess's output fails the same way without
  `PYTHONIOENCODING=utf-8`. ([Story agent](SCRIPTS.md#story-agent))
- ✓ **The recording of a story agent's episode stops with `invalid_script` („Ein vollständig geprüftes Skript wird
  benötigt“):** until 2026-11-01 the recording asked every script run for the stages writing and polishing and for the
  planned scenes. A story run has the story stage and the agent's own chapters (`episode_audio.reviewed_episode`).
  Resume the recording.
- ⚠ **`scripts/audit-counts.py` counts no redefined terms on an old project, or on a series written since
  2026-11-01:** it takes the established terms from the earlier episodes' `teaching_plan.yaml`. Plans written before
  `Concept.terms` carry opaque concept IDs (`c01`, `c07_kv_cache`), and episodes the story agent wrote have no teaching
  plan at all (D-184). Pass the spoken terms with `--terms "Token,Query,…"`. ([Advisories](TEACHING.md#advisories))
- ⚠ **The story agent's command scripts are not in its folder:** since `story_agent.v6-commands` they and their
  `context.json` lie in `story/<ep>.commands/` beside it, and the story folder holds no `context.json` (D-222). A
  session left running across the code update falls back to the folder's own `context.json`.
  ([What the session gets](SCRIPTS.md#what-the-session-gets))
- ✓ **The story agent's search over the earlier episodes found nothing:** Claude Code's Grep and Glob leave out what a
  `.gitignore` names, and a project folder's own one (`storage.init_project`) names everything in it. The session
  folder holds an `.ignore` file that lets them in (`story_agent.SEARCHABLE`); without it, a search answers "no
  matches", never an error.

## Audio

- ⚠ **A pace set for one language must not reach recordings of another:** `speech.selected_audio` returns the whole
  workspace choice, the pace of every language included (`AudioChoice.pace`). Bind or compare a recording only through
  `AudioChoice.for_language(config.language)`, as `episode_audio`, the Studio's „already recorded“ mark and the
  re-render check do; the whole choice would ask every German episode for a new approval after an English setting. A
  Studio still running the code from before the pace refuses a settings file with `pace` (unknown field): restart it
  after the update, then set the pace. ([Speaking pace per language](AUDIO.md#speaking-pace-per-language))
- ⚠ **A stopped Gemini recording asks for a new approval after an update:** its inputs bind the file hash of its
  engine, `speech.py` for OpenRouter and `google_speech.py` for Google (`worker_sha256` in `episode_audio`), so any
  change to that file ends the resumability of every recording of that route not yet finished (`inputs_changed`;
  Transformer ep_010, 2026-10-04). Approve the episode again: the new run takes every segment or passage already
  spoken from `cache/audio/gemini` or `cache/audio/google`, whose keys hold the text and the voices, not the code.
  Change an engine file only while no recording of its route is open. Line endings alone no longer count: the hash is
  taken of the file's LF form, and the raw and the CRLF hash stay accepted on resume (D-233). After the
  `.gitattributes` change of 2026-11-14 the next checkout writes the four engine files with LF on Windows too.
- ✓ **Switching an episode from OpenRouter to Google records it completely again:** the two routes share no cache
  (one segment against a passage of several) and an approval names its provider. The old recording stays until the
  new one is published.
- ✓ **An approval for Google is refused with „Der Ausdruck wurde seit dem Lesen neu gesetzt“ although nothing was set
  again:** until 2026-10-07 the check compared the episode's old `expression.json` (placed without listener
  reactions), which the reading page no longer shows for Google. Such a reading counts as none now
  (`episode_audio.reading_hash`); restart the Studio after the update. To read the tags before recording, use
  "Place expression again" („Ausdruck neu setzen“). ([Tags are part of reading the script](AUDIO.md#tags-are-part-of-reading-the-script))
- ✓ **A wrong Google key comes back as HTTP 400, not 401:** Google names it `API_KEY_INVALID`; the recording stops
  with `google_authentication` and shows Google's message. Store the right key under "Google key" („Google-Key“), then resume.
  ([Keys, errors and limits](AUDIO.md#keys-errors-and-limits))
- ✓ **Google stops a recording with `google_quota` at once instead of waiting:** the key's daily quota is used up,
  which waiting minutes cannot lift. Resume after the quota resets, or raise the tier in Google AI Studio.
  ([Keys, errors and limits](AUDIO.md#keys-errors-and-limits))
- ✓ **A literal pipe or angle bracket in a spoken text:** since 2026-11-14 `<`, `>` and `|` in a segment's text or a
  spoken form are spoken as words, and a lone `|` is dropped (D-232), so a pipe there no longer becomes the other
  host's reaction and ElevenLabs no longer drops the words inside an unknown `<…>`. A reaction can no longer be
  written into a spoken form: only the expression layer places reactions (`|mhm|`).
  ([Segments, cache and assembly](AUDIO.md#segments-cache-and-assembly))
- ✓ **Every chapter of a Qwen recording fails as `invalid_audio` after the GPU work:** `runtime.tts_revision` was
  `main`, while the worker records the commit it actually loaded. `pla init` pins the known commit
  (`cli.pinned_revision`); when it knows none it says so, and you enter the commit in `project.yaml` before the first
  Qwen recording. ([Qwen](AUDIO.md#qwen))
- ✓ **A Qwen recording stops with `CUDA_UNAVAILABLE` or `MPS_UNAVAILABLE` after a driver change or on another
  machine:** an explicit `cuda:0` or `mps` never falls back; only `auto` does. Fix the driver, or set
  `runtime.tts_device` to `auto` or `cpu` and start a new run (`qwen_worker.select_device`).
  ([Device, model and first check](OPERATIONS.md#device-model-and-first-check))
- ✓ **After editing `language` or `voice_profile` in `project.yaml`, `resume` still uses the old voices:** a resume
  continues only runs with unchanged inputs. Start a new `audio-probe` run.
  ([Make a sample and resume it](OPERATIONS.md#make-a-sample-and-resume-it))
- ⚠ **An audio run started before a code update refuses to resume:** the run hashes its worker files (`speech.py`,
  `qwen_worker.py`), so a change to their content makes its inputs differ (line endings alone do not, D-233). Start a
  fresh audio run; approvals stay valid, and cached segments whose spoken text equals their script text are reused.
- ✓ **A Gemini recording stops at once with `openrouter_privacy` (HTTP 404):** the OpenRouter account allows only Zero
  Data Retention providers, which excludes Google's speech model. Allow it at openrouter.ai/settings/privacy, then
  resume; the error names the setting (`speech.py`). ([Keys, errors and limits of the check](AUDIO.md#keys-errors-and-limits-of-the-check))
- ✓ **Gemini reads a style direction such as „Sag es fröhlich:“ aloud:** written directions are part of the input
  text. A Google recording sends each role's style in its own field; for OpenRouter use only the allowed inline tags,
  the expression check admits nothing else (`expression.py`). ([Style directions](AUDIO.md#style-directions))
- ⚠ **Recordings in another project seem to stall without an error:** a 429 in any project makes all Gemini
  recordings wait through `projects/.gemini_throttle.json`, for up to about three minutes. Wait; only a persisting
  limit stops an episode. ([Rate limits and transient errors](AUDIO.md#rate-limits-and-transient-errors))
- ✓ **The audio approval or a re-render is refused after "Place expression again":** the approval is bound to the hash of
  the expression tags you read. Read the episode again with the current tags and approve again.
  ([Tags are part of reading the script](AUDIO.md#tags-are-part-of-reading-the-script))
- ✓ **An episode near the part length failed with `duration_exceeded` after paid synthesis:** until 2026-10-04 parts
  were sized with the planned pause instead of the applied minimum. Since one episode is one MP3 (D-128) there are no
  parts, and assembly applies the minimums through `audio.applied_pause`. ([Pause minimums](AUDIO.md#pause-minimums))
- ⚠ **A player shows no „KI-generiert“ (AI-generated) comment for an exported MP3:** FFmpeg 9 writes the `comment`
  tag as a TXXX frame named "comment", not as a COMM frame, and a player that reads only COMM shows nothing. The tags
  are there (`ai_marking_embedded` in `audio_report.json`, read back with ffprobe); a real COMM frame would need a
  tagging library, a new dependency (V-42). ([Exports and listening sheet](AUDIO.md#exports-and-listening-sheet))
- ✓ **After the update a companion kit is gone from the recording page and the podcast ZIP:** a kit of
  `publish_kit.v1` has no transparency note (D-154), so it is no longer shown or zipped (`publish_kit.KIT_VERSION`).
  Make the kit again ("Companion material" („Begleitmaterial“) or `pla publish-kit`); its saved descriptions are reused without a model call.
  ([Exports and listening sheet](AUDIO.md#exports-and-listening-sheet))
- ✓ **Between two passages an ElevenLabs recording has a short sound like a cut-off word:** the take started on the
  next passage's text, which it gets as context. Since 2026-12-29 assembly cuts it; an older recording is rid of it
  when it is approved again, from the cache and without credits. ([Stray sounds](AUDIO.md#stray-sounds-at-a-passages-end))

## Logs and security

- ⚠ **A credential shows up in `<project>/studio/stderr/<job>.log`:** a worker that dies outside its own error
  handling leaves Python's raw traceback there; the log files and the Studio's view of that tail are filtered
  (`logs.scrub`), this file is not. The next job removes it once it is an hour old; don't share it before.
  ([Credentials in traces, diagnostics and logs](SECURITY.md#credentials-in-traces-diagnostics-and-logs))
- ✓ **`pla script … --api-key "KEY"` stops with `invalid_request`:** a key given as a value is refused unread, because
  it would stand in the process list and the shell history. Use `--api-key` without a value or set
  `OPENROUTER_API_KEY` (`cli.py`). ([OpenRouter key on the command line](SECURITY.md#openrouter-key-on-the-command-line))
- ✓ **"No hidden key input possible; use OPENROUTER_API_KEY." in an IDE task or a pipe:** a non-interactive terminal
  cannot ask for the key hidden, and the prompt aborts instead of reading it visibly. Set `OPENROUTER_API_KEY`, or
  `ANTHROPIC_API_KEY` for `claude_api` (`cli.hidden_key`).
  ([OpenRouter key on the command line](SECURITY.md#openrouter-key-on-the-command-line))
- ✓ **A research run stops with `local_source_outside`, or a script run with `invalid_request`:** a `local_sources`
  entry is absolute or leaves the project folder. Copy the file into the project folder or upload it in the Studio,
  then adjust `local_sources` (`research.py`, `scripting.py`). ([Local files](SECURITY.md#local-files))
- ⚠ **Windows asks on the first LAN start whether Python may use the network:** the LAN mode listens on all
  interfaces. Allow only „Private Netzwerke“ (private networks). ([Studio access](SECURITY.md#studio-access))

## Tests on Windows

- ⚠ **Temporary test directories cannot be removed on Windows:** a log file handle stays open for the life of the
  process, and Windows refuses to delete an open file. Tests that call `configure_logging` must call
  `release_logging` or close the handlers first. ([Rules for the tests themselves](../AGENTS.md#rules-for-the-tests-themselves))
- ✓ **Tests fail with "is not in the subpath of", or a job shows `interrupted`, when `TEMP` is a short path such as
  `C:\Users\ABCDEF~1\…`:** a test handed an unresolved root to code that expects the resolved one every entry point
  passes. The affected `setUp`s resolve their root. ([Rules for the tests themselves](../AGENTS.md#rules-for-the-tests-themselves))
- ⚠ **`test_research_parallel` fails about one run in three on Windows:** a raw `Path.read_text` on a file another
  research worker writes (`budget.json`, `research_questions.json`) races there. Read such files through
  `storage.read_text`. ([Rules for the tests themselves](../AGENTS.md#rules-for-the-tests-themselves))
- ⚠ **The Python suite is green, but the audio integration tests were skipped:** they run only when `ffmpeg` and
  `ffprobe` are on `PATH` (`skipUnless(shutil.which("ffmpeg") …)`), and `scripts/setup-ffmpeg.ps1` does not change the
  system `PATH`. Run the two `PATH` lines from [FFmpeg](OPERATIONS.md#ffmpeg) before the suite. In CI every test leg
  checks `ffmpeg -version && ffprobe -version` first and fails without them.
- ⚠ **A browser test that sets `project` too early:** the page's start-up read ends on the overview, which counts as
  leaving the project, so its replies would be dropped (D-241). `await settled()` before setting `project`.
- ✓ **A Studio test picks up the machine's keys or starts a real worker:** the Studio tests blank every key variable
  (`ELEVENLABS_API_KEY` and the others of `key_store.SECRET_VARIABLES`) and guard against a real `studio_worker`
  start.
