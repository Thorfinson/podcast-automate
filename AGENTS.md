# Agent instructions for podcast-automate

Commands, layout and conventions for coding agents and contributors, then the testing rules: which tests to run
when. Claude Code loads this file through `CLAUDE.md`. What the product does and how the docs are organised is in the
[README](README.md).

## Commands

Windows (PowerShell); macOS and Linux use `.venv/bin/…` and `sh scripts/setup.sh`.

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]" # install or update the controller and Ruff (no pla process may be running)
.\.venv\Scripts\python.exe -m ruff check .             # lint, about a second; CI's first check
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup-ffmpeg.ps1  # once: FFmpeg into tools/ffmpeg/bin
.\.venv\Scripts\pla.exe studio                         # run the Studio on http://127.0.0.1:8765
.\.venv\Scripts\pla.exe doctor --skip-tts              # check the installation without local Qwen
.\.venv\Scripts\python.exe scripts\test_map.py --check # does the test map below name every test module that imports a module
```

The test commands are under [The two suites](#the-two-suites). Installing and updating in detail:
[OPERATIONS](docs/OPERATIONS.md).

## Layout

| Path | Content |
| --- | --- |
| `src/podcast_automate/cli.py` | `pla` entry point; one subcommand per run kind |
| `src/podcast_automate/research*.py`, `question_*.py`, `sources.py`, `jev.py` | Research run: sub-questions, reading, answer review, dossier |
| `src/podcast_automate/scripting.py`, `script_*.py`, `story_agent.py`, `narration.py`, `cast.py`, `teaching*.py`, `series_review.py`, `series_chain.py` | Script run: plan, story material, the story agent's sessions, reviews, the series review |
| `src/podcast_automate/episode_audio.py`, `audio.py`, `speech.py`, `google_speech.py`, `elevenlabs_speech.py`, `speech_takes.py`, `parallel_speech.py`, `qwen_worker.py` | Audio run: synthesis, assembly, export |
| `src/podcast_automate/claude_code.py`, `codex*.py`, `openrouter.py`, `provider_pool.py`, `subscriptions.py`, `web_search.py` | Text provider adapters, the per-call provider choice and the Perplexity web search |
| `src/podcast_automate/studio*.py`, `key_store.py`, `locales/`, `web/` | Local Studio server, worker processes, the browser UI and the interface catalogs (`studio_text.py`, `locales/de.json`, `locales/en.json`) |
| `src/podcast_automate/content_text.py` | The fixed words of exports, research files and download names per content language |
| `src/podcast_automate/models.py`, `storage.py`, `errors.py`, `runner.py`, `trial.py`, `project_versions.py` | Shared contracts, file I/O, errors, the run manifest, the trial project's limits and new versions of a project |
| `src/podcast_automate/prompts/` | Every model instruction as a text file ([prompts README](src/podcast_automate/prompts/README.md)) |
| `tests/` | Python suite (`test_*.py`, fixtures in `*_fixtures.py`) and the browser suite `studio_ui.test.cjs` |

The other top-level folders are in the [README](README.md#layout). `projects/`, `runs/`, `.studio/`, `tools/ffmpeg/`,
`.venv/` and `.venv-tts/` are local and git-ignored.

## Conventions

- Raise `errors.AppError` with a stable `code`; the Studio and the manifest show the code and the English Studio
  explains it by its catalog text `error.code.<code>` (D-200), so renaming one is a behaviour change and a new one
  needs its text in both catalogs.
- Write project files through `storage` (`atomic_text`, `write_json`, `write_yaml`); read files that another worker
  may be writing through `storage.read_text`.
- A model call carries a `prompt_version` tag. Bump it when the meaning of its prompt changes; checkpoints are bound
  to the prompt hash, so a changed prompt re-runs only the calls it affects.
- Code, comments and docs are English. Studio text comes from `locales/<lang>.json` (`de` and `en`, the same keys;
  `de.json` is the German source) through `studio_text.t()`; pipeline messages, run files and receipts are never
  translated; exports follow the content language (`content_text.py`); the CLI is English
  ([Languages](docs/ARCHITECTURE.md#languages)).
- Docs: every fact has one home; the doc index is in the [README](README.md#docs). When you change a documented fact,
  update its owner doc in the same change and bump its `last_reviewed`. Unverified items go into the verification
  list of the active plan in `docs/specs/`; decisions into [DECISIONS](docs/DECISIONS.md); traps into
  [GOTCHAS](docs/GOTCHAS.md); user-visible changes into [CHANGELOG](CHANGELOG.md).

## Before you change…

| If you touch | Read first |
| --- | --- |
| Provider choice, quotas, budgets, approvals, resume | [BUSINESS_LOGIC](docs/BUSINESS_LOGIC.md) |
| Research modules | [RESEARCH](docs/RESEARCH.md) |
| Script, story agent, teaching or series review modules | [SCRIPTS](docs/SCRIPTS.md), [TEACHING](docs/TEACHING.md) |
| Audio, speech, spoken forms | [AUDIO](docs/AUDIO.md) |
| Studio server or `web/` | [STUDIO](docs/STUDIO.md) |
| Studio text, the catalogs, export wording or the CLI's language | [ARCHITECTURE](docs/ARCHITECTURE.md#languages) |
| Text provider adapters, the Perplexity web search | [ARCHITECTURE](docs/ARCHITECTURE.md#text-provider-adapters), [SECURITY](docs/SECURITY.md) |
| Keys, local file access, the Studio's network access | [SECURITY](docs/SECURITY.md) |
| Prompts | [prompts README](src/podcast_automate/prompts/README.md) and the prompt row under [When to run what](#when-to-run-what) |

## The two suites

| Suite | Command | Size | Needs |
| --- | --- | --- | --- |
| Python | `python -m unittest discover -s tests` | about 1,600 tests, about 11 minutes on CI (16 on a Windows desktop); a third of it with `python scripts/test_shards.py --run 1 3` (CI runs the three thirds side by side) | `ffmpeg` and `ffprobe` on PATH |
| Browser logic | `node --test tests/studio_ui.test.cjs` | about 280 tests, about 2 s | Node 22 |
| Lint | `ruff check .` | the whole repository, about 1 s | Ruff, the version pinned in `pyproject.toml`'s `dev` extra (`pip install -e ".[dev]"`), which CI installs too |

Model calls, downloads and speech synthesis are simulated in both suites; FFmpeg assembly is real.
No account, API key, GPU or network is needed. Never add a test that performs a real model call.
Real-model checks live under `evals/` and are run by hand.

Windows setup (PowerShell), after `scripts/setup-ffmpeg.ps1` has run once:

```powershell
$env:PATH = "$PWD\tools\ffmpeg\bin;$env:PATH"
.\.venv\Scripts\python.exe -m unittest discover -s tests
node --test tests/studio_ui.test.cjs
```

macOS and Linux use `.venv/bin/python` after `sh scripts/setup.sh`. Leave `.venv-tts` alone: it holds
several gigabytes of PyTorch and any scan of it takes minutes.

## When to run what

| Situation | Run |
| --- | --- |
| Editing one source module | The test modules mapped to it below, plus those mapped to any module you moved a function into or out of. |
| Editing `web/app.js` or `web/*.html` | The browser suite, and `test_expression` for `app.js` (it reads `EXPRESSION_KINDS` from the source). |
| Editing `models.py`, `storage.py`, `errors.py`, `runner.py` or any `tests/*_fixtures.py` | The full Python suite. Nearly every test builds on these. |
| Editing `prompts/*.txt` or `prompts.py` | `test_prompts` plus the tests mapped to every module that composes the changed text. If the meaning changed, bump the `prompt_version` tag at the call site and check it on a real episode by hand (`evals/research_lean` writes one with the story agent and judges it, [its README](evals/research_lean/README.md)). |
| Editing `logs.py` or anything that keeps a file open for the life of the process | `test_logs`, `test_cli`, `test_core`, `test_key_store` (a refused store never logs a key) and `test_studio_automation` (a worker's log is released), then confirm on Windows. Open handles break temp-directory cleanup there and nowhere else. |
| Editing `claude_code.py`, `subscriptions.py` or `provider_pool.py` | Their mapped tests plus `test_scripting`, `test_research`, `test_status_summary`, `test_studio`, `test_text_selection`, `test_story_agent` and `test_run_budget`. Every run goes through the pool; the fixed-provider path must stay free of quota queries. |
| Before committing or opening a pull request | `ruff check .`, `scripts/test_map.py --check` and both full suites, green. |
| CI (`.github/workflows/tests.yml`) | The `lint` job (Ruff, `scripts/test_map.py --check` and `node --check` of `app.js`) and the `changes` job (`scripts/ci_changes.py`): a change of only files no test reads (docs, `site/`, `evals/` other than `evals/research_evidence/`, top-level Markdown other than `README.md`, the issue and pull request templates) skips the tests; a renamed file counts at its old and its new path, and `README.md` and `LICENSE` count as inputs of the package build. Any other change runs both suites on one runner, Linux with Python 3.13, the Python suite in three shards (`scripts/test_shards.py`), against the installed package, after a check that `ffmpeg` and `ffprobe` are on PATH (without them the audio integration tests would skip). The check `tests passed` sums them up; the ruleset on `main` requires it and `lint` (D-205). macOS, Windows and Python 3.12 run on a release and its dry run (D-209). A superseded run of a pull request is cancelled automatically; a push to `main` is never cancelled or replaced, since its change set is the diff to the push before. Every action is pinned by commit SHA with its version as a comment; Dependabot moves both. |
| Release (`.github/workflows/release.yml`) | On a pushed tag `vX.Y.Z`: checks that the tagged commit is on `main` and the tag against `pyproject.toml` and the version's CHANGELOG section, lints as CI does, builds and checks the sdist and the wheel (`build` and `twine` pinned in the `release` extra), runs both suites on Linux, macOS and Windows with Python 3.12 and 3.13 against the built wheel (three shards each, two on macOS, each after the FFmpeg check), then creates the GitHub release with the wheel and the sdist attached; nothing is published to PyPI (D-203) ([Release a version](docs/OPERATIONS.md#release-a-version)). Run by hand (Actions › Release › Run workflow) it is a dry run of the branch: build and every system's tests, no tag check, no release (D-209). |
| Before tagging a release | Tag only a `main` commit whose `tests passed` check passed with the test legs run. CI tests Linux only; for a change that may behave differently on Windows or macOS (paths, processes, file locks, FFmpeg), run the release workflow's dry run on `main` first. |

A green subset is not evidence that the suite passes. Tests patch functions where they are looked up,
for example `patch("podcast_automate.script_pipeline.research_foundations")`. Moving a function between
modules breaks such a patch silently, and only the full suite shows it.

## Choosing what to run

Agents run tests only as this policy selects them. It is the standard the suites are reviewed against:
meaningful protection per unit of cost, not test count, lines or coverage.

- Select by the mapping below, including transitive dependents. A module that a function moved into or
  out of, a shared helper, a fixture, a schema and a prompt all count as changed. Filename proximity, a
  test's name or a judgement call alone never justify leaving a mapped test out; when the mapping looks
  unreliable, broaden the selection instead of narrowing it.
- During implementation, run the focused technical tests and the affected business-rule tests and keep
  a small, cheap baseline green. Before a commit or pull request, run both suites in full. Before a
  release, tag only a `main` commit whose CI test legs passed; the release workflow then runs both
  suites on Linux, macOS and Windows against the built wheel, as its dry run does by hand (D-209).
- Broader or expensive checks (the real-model evals under `evals/`, a mutation or timing pass) run by
  hand or on a named trigger, never silently skipped. A deferral states why it is acceptable, what
  triggers the run, who owns it and which risk remains until then.
- A passing subset is not evidence that the suite passes, and an unchanged business rule is no reason
  to skip its test: helpers, schemas, rounding, time, configuration and wiring change outcomes too.
- Never make a run green by retrying, skipping or relaxing an assertion. A failure is a finding until it
  is explained; a quarantine names the lost protection, an owner, a deadline and a compensating check.
- Report honestly: what ran, how long it took, what was not run and why. Fewer test functions are not
  less compute, one green run says nothing about flakiness, and a proposed command is not an executed one.

## Source module to test modules

Derived from imports and patch targets in `tests/test_*.py`, then curated: a line also names the test
modules a change reaches through transitive dependents. Regenerate the raw list with
`scripts/test_map.py` (see the end of this section) when modules move, and fold its additions in here.

- `attachments` → `test_attachments`, `test_project_versions` (what a new version copies)
- `audio`, `episode_audio` → `test_audio`, `test_episode_audio`, `test_speech_takes`, `test_expression`, `test_google_speech`, `test_parallel`, `test_series_review`, `test_speech`, `test_studio`, `test_story_agent` (a story agent's episode is accepted for recording), `test_voice_samples`, `test_content_text` (the English export), `test_elevenlabs_speech`, `test_third_host`; both compose `spoken_forms`, and `assemble` needs real FFmpeg for the chapter and pause checks; the montage progress the Studio shows is asserted in `test_audio` and read back in `test_studio`; the stray sound at an ElevenLabs take's end (`audio.clean_end`) in `test_audio` and, through a whole recording, in `test_elevenlabs_speech`. `speech` imports `audio.silent_runs` and `audio.PAUSE_TAGS` for the Gemini health gate, so a change to either also selects the `speech` line
- `claude_code` → `test_claude_code`, `test_provider_pool`, `test_research`, `test_scripting`, `test_status_summary`, `test_story_agent`, `test_run_budget` (a script run on the key), and every module whose script run patches `claude_code.claude_command` with the fake story agent: `test_episode_audio`, `test_google_speech`, `test_parallel`, `test_third_host`; the API-key mode (`claude_api`: its environment, the `apiKeySource` guard and the `anthropic_*` failures) is in `test_claude_code`
- `cli`, `doctor` → `test_cli`, `test_research_extension` (`pla research --extend`), `test_provider_pool`, `test_research_plan_gate` (`--approve-plan` and `pla approve --research-plan`), `test_research_resilience`, `test_trial` (`pla init --trial`), `test_project_versions` (`pla new-version`), `test_publish_kit` (`pla publish-kit`); resume through the CLI is also exercised by `test_episode_audio`, `test_openrouter`, `test_research`, `test_scripting`. The Studio's connection check reaches `doctor` through `studio_worker.perform` (action `check`) in `test_speech`, `test_core` and `test_studio`
- `content_text` → `test_content_text` (the German goldens and the English exports), `test_third_host`; it feeds `downloads`, `publish_kit`, `script_artifacts`, `episode_audio`, `audio`, `teaching`, `research.render_dossier` and `render_open_questions`, `question_research`, `research_quality`, `research_gap_probe`, `script_pipeline` and `voice_samples`, so a change to its table selects their lines too
- `codex`, `codex_stream`, `call_activity`, `model_trace`, `structured_trace`, `process` → `test_codex`, `test_codex_stream`, `test_setup_schema`, `test_model_trace`, `test_status_summary`, `test_studio_progress`, `test_research_resilience`, `test_platforms`, `test_evidence_contracts`, `test_scripting`, `test_teaching`, `test_story_agent` (`process`); the app-server quota RPC in `codex_stream` is covered by `test_subscriptions` and reached through `subscriptions` by `test_provider_pool` and `test_studio`, the Claude stream observer in `call_activity` and the trace view of `model_trace` by `test_claude_code`, and the call subject a parallel script stage sets by `test_parallel`. No test imports `codex_stream` or `structured_trace` directly; they are reached through `codex` and `subscriptions`, and through `model_trace`
- `cost_estimate` → `test_cost_estimate` (the per-call figure's source order, the ten priced attempts, the fallback for an attempt without a reported cost, the money block of a projection), `test_run_budget`, `test_script_budget`, `test_question_research`, `test_studio_progress`; the module is read through the `cost` block of the `question_budget` and `script_budget` projections, `research.add_money` (`fallback_usd`) and `studio_progress` (`spent_usd`)
- `editorial`, `prompts` → `test_prompts`, `test_teaching`, `test_episode_framing`, `test_scripting`, `test_series_arc`, `test_teaching_research`, `test_research_audit`, `test_story_agent`, `test_question_research`
- `evidence_models` → `test_evidence_contracts`, `test_evals`, `test_question_answering`, `test_question_research`, `test_research_audit`, `test_research_quality`, `test_content_text`, `test_scripting`, `test_story_agent`; it is a schema that the `question_*`, `research_*`, `script_models`, `script_pipeline` and `teaching_research` modules embed, so their lines apply as well
- `jev` → `test_jev`, `test_teaching_research` (a German gap only Jev finds, end to end), `test_studio` (the switch and the key handover), `test_keyed_requests`; `evals/jev_decisions/run.py` measures it against real runs by hand
- `elevenlabs_speech` → `test_elevenlabs_speech` (passages, the reading in ElevenLabs' words, request, errors, the account's voices, a whole ElevenLabs episode with real FFmpeg, a project's own choice), `test_studio` (`OwnAudioTests`: the ElevenLabs key, the voice list, the own choice and its key reminder), `test_key_store`, `test_keyed_requests`, `test_speech_takes`, `test_third_host`; it imports `google_speech` (`balanced_cuts`, `heard_texts`), `speech` and `expression`, so a change to any of them selects this line too, and `parallel_speech`, `episode_audio`, `studio` and `studio_worker` import it
- `google_speech` → `test_google_speech` (passages, request, errors, a whole Google episode with real FFmpeg, the conversation sample), `test_studio` (the Google key, its reminder and queue, `/api/pair-sample`), `test_expression` (listener reactions), `test_elevenlabs_speech`, `test_keyed_requests`, `test_speech_takes`, `test_third_host`; it imports `speech` and `expression`, so a change to either selects this line too, and `parallel_speech`, `voice_samples` and `episode_audio` import it
- `expression` → `test_expression`, `test_prompts`, `test_google_speech`; the recording tests there run `episode_audio` with a Gemini choice and a patched `episode_audio.AdapterPool`, `tag_episode` for reading and `studio_worker.express_published` after a script run; `test_studio` covers the approval bound to the tags read
- `execution`, `parallel_speech` → `test_parallel`, `test_research_parallel`, `test_speech`, `test_trial`; the Jev default of a new German project is asserted in `test_studio` and its keyless fallback in `test_teaching_research`. `parallel_speech` delegates each segment to `speech.run_gemini_tts` with the shared cache locked, so a change there selects the `speech` line, which already holds `test_parallel`
- `key_store` → `test_key_store`, `test_studio` (the Studio with an in-memory store: loading at start, storing, removing, the CORE key's way to a worker); `studio` builds it only in `serve`, so no test opens the system's credential store
- `logs` → `test_logs`, `test_cli`, `test_core`, `test_key_store` (a refused store never logs a key), `test_studio_automation`
- `models`, `errors`, `runner` → the full Python suite (see the table above); `test_core` covers the manifest, probe and status paths of `runner` directly
- `openrouter` → `test_openrouter`, `test_setup_schema`, `test_provider_pool`, `test_research` (both patch `OpenRouterAdapter.structured`), `test_web_search` and `test_keyed_requests` (`openrouter.NoRedirect`)
- `cast` (the hosts' parts and the third host's cast note, until D-184 in `polishing`) → `test_third_host`, `test_story_agent`, `test_scripting`, `test_series_review`; every script prompt and the agent's task compose it
- `provider_pool` → `test_provider_pool`; `text_generation_settings` lives here and is exercised by `test_scripting` and `test_text_selection`; the `billing.json` rows it writes for `claude_api` and OpenRouter are counted by `research.settle_call` and `reconcile_budget` in `test_run_budget`; the search through Perplexity (`AdapterPool.searched`, `with_web_search`, `read_billing` over `search_plan/`) is exercised by `test_provider_pool` and, through a whole research run, `test_research`
- `question_research`, `question_answering`, `question_synthesis`, `question_scope`, `question_budget`, `question_dependencies`, `question_ownership`, `question_sources` → `test_question_research`, `test_research_extension`, `test_question_answering`, `test_research_audit`, `test_research_parallel`, `test_research_plan_gate`, `test_research_resilience`, `test_research_invariants`, `test_evidence_contracts`, `test_model_trace`, `test_content_text`, `test_source_types`, `test_trial` (the trial's limits in `question_budget`); `question_ownership` is reached only through `question_synthesis`
- `script_advisories` → `test_script_advisories`, `test_prompts`, `test_third_host`; the report field is asserted by `test_scripting`
- `research_gap_probe` → `test_gap_probe`, `test_jev`, `test_question_research`, `test_research`, `test_research_quality`, `test_scripting`, `test_teaching_research`, `test_content_text`
- `publish_kit`, `prompts/publish_kit.txt`, `prompts/podcast_kit.txt` → `test_publish_kit` (also `pla publish-kit`, with `--podcast` the whole podcast's kit and transcript), `test_prompts`, `test_content_text` (the English podcast kit), `test_cli`; it imports `episode_audio.expression_invoke`, `script_text_generation` and `script_pipeline.carried_runs` (a revision's carried supplements) and reads the script run's `inputs.json`, `teaching/<ep>/supplement*/` (its own and the carried runs') and the recording's `chapters.json`, so a change to `episode_audio`, `teaching_research.apply_foundations`, `scripting.run_inputs` or the export layout of `audio.assemble` selects `test_publish_kit` too; the Studio side (`studio.publish_view`, `studio.podcast_kit_view`, the `publish_kit` worker job, both kits in `downloads.podcast_zip`, the kit's own `/download/<project>/kit/` route) is in `test_publish_kit` as well, so a change to `studio`, `studio_worker` or `downloads` selects it; the podcast kit's panel is in the browser suite
- `project_versions` → `test_project_versions` (what a new version copies and leaves behind, numbering, the starting library, a failed copy, the Studio route, `pla new-version`), `test_research` (a version's first research with the old version's sources as its library); `research` imports it for `latest_research_run` and the `seed_corpus` check, so the `research` line applies too, and it reads `provided_works` and `execution.default_jev_probe`; the version label, the card menu's „Neue Version anlegen“ and the research start's library choice are in the browser suite
- `provided_works` → `test_provided_works`, `test_question_answering`; the run reading a provided work and retrying its question in `test_question_research`, the raw upload route in `test_studio`, the book limits of `pdf_text` in `test_research`; the research page's list of missing works in the browser suite
- `research_dates`, source types, idea sources and task aims (`research_models`, `research_tasks`, `research_evidence`, `question_research.check_aims`, `sources.import_source`, `pdf_text`) → `test_source_types` in addition to the research list below; the starting library (`sources.load_library`) → `test_research`
- `research_extension` (questions added to a finished research, D-292), `prompts/research_discovery_extension.txt`, `prompts/question_plan_extension.txt` → `test_research_extension` (a whole added run on a finished one, its plan gate and cap, a resume, the finished run byte-identical, the refusals, the Studio's offer and start, `pla research --extend`), `test_prompts`, `test_studio`; `research`, `question_research` (its `ExtensionMixin`), `question_budget`, `question_answering`, `question_sources` and `studio` read it, so a change to any of them selects `test_research_extension` too; the research page's offer and the plan card's line are in the browser suite
- `research` and every `research_*` module → `test_research_extension`, `test_source_types`, `test_research`, `test_research_audit`, `test_research_parallel`, `test_research_plan_gate`, `test_research_invariants`, `test_research_migration`, `test_research_quality`, `test_research_refinement`, `test_research_resilience`, `test_research_status`, `test_evidence_contracts`, `test_question_research`, `test_question_answering`, `test_provided_works`, `test_gap_probe`, `test_attachments`, `test_parallel`, `test_run_budget`, `test_prompts`, `test_provider_pool`, `test_model_trace`, `test_project_versions` (`latest_research_run`), `test_content_text`; `research_ledger` is also read by `test_studio`, `test_studio_progress` and `test_teaching_research`, `research_models` by `test_cli`, `test_narration`, `test_planning`, `test_publish_kit`, `test_scripting`, `test_source_reading` and `test_teaching_research`, `research_evidence` and `research_review` by `test_evals`, which replays `evals/research_evidence`, and `research_quality.partly_supported` (the clauses a source does not cover) by `test_scripting` and `test_story_agent`
- `run_budget`, `script_budget`, `script_checkpoints` → `test_run_budget`, `test_research_extension`, `test_script_budget`, `test_cost_estimate`, `test_question_research`, `test_research`, `test_research_parallel`, `test_research_plan_gate` (plan approvals and their receipts), `test_research_resilience`, `test_studio`, `test_studio_progress`, `test_studio_automation`, `test_teaching_research`, `test_provider_pool`, `test_cli`, `test_scripting`, `test_series_review`, `test_story_agent`, `test_trial` (the trial's limits in `script_budget`)
- `provider_pool`, `subscriptions`, `claude_code` → `test_provider_pool`, `test_subscriptions`, `test_claude_code`, `test_research_resilience`, `test_studio`
- `music` (a podcast's piece of music, D-189) → `test_audio` (the montage's places, chapter marks and loudness with real
  FFmpeg), `test_episode_audio` (the binding, a changed file, the show notes' credit), `test_publish_kit` (the credit
  in both kits), `test_parallel` (the approval's `music_hash`, an outdated recording, a broken file on the card),
  `test_project_versions` (a new version keeps the piece) and the browser suite (the approval card); `audio`,
  `episode_audio`, `publish_kit`, `project_versions` and `studio` import it, so their lines apply too
- `narration` (the story material, the story research's settled codes and the scope of a scoped repair) → `test_narration`, `test_story_agent`, `test_scripting`, `test_teaching_research`, `test_script_budget`, `test_run_budget`, `test_studio_progress`; `script_pipeline` and `story_agent` import it and it imports `teaching`, so a change to `teaching` selects this line too; its fixture answers live in `tests/narration_fixtures.py`, which the script fixture uses
- `scripting`, `script_pipeline`, `script_checks`, `script_artifacts`, `script_models`, `script_evidence` → `test_series_chain`, `test_narration`, `test_series_arc`, `test_scripting`, `test_cli`, `test_teaching`, `test_teaching_research`, `test_story_agent`, `test_parallel`, `test_planning`, `test_provider_pool`, `test_run_budget`, `test_series_review`, `test_episode_framing`, `test_openrouter`, `test_speech`, `test_studio`, `test_studio_scripts`, `test_text_selection`, `test_evidence_contracts`, `test_episode_audio`, `test_expression`, `test_research_quality`, `test_script_advisories`, `test_content_text`, `test_elevenlabs_speech`, `test_google_speech`, `test_publish_kit`, `test_research`, `test_research_extension`, `test_third_host`
- `series_review` → `test_series_chain`, `test_series_review`, `test_series_arc`, `test_scripting`, `test_cli` for the standalone `pla series-review`. `test_series_review` also stops a run with a series correction at each of its model calls and resumes it (the second-longest module, about 80 s on CI by `scripts/test_shards.json`, since each run starts the fake story agent); it guards every checkpoint of `script_pipeline`, `teaching` and `series_review`
- `sources`, `pdf_text`, `downloads` → `test_research_extension`, `test_source_reading` (charsets, a page's parts and blocks, a PDF's own data, dates, an address that does not answer), `test_downloads`, `test_attachments`, `test_evidence_contracts`, `test_question_research`, `test_research`, `test_research_migration`, `test_research_parallel`, `test_research_resilience`, `test_teaching_research`, `test_provided_works`, `test_project_versions`, `test_source_types`, `test_story_agent` (`sources.load_library`), `test_content_text` and `test_publish_kit` (`downloads`); `downloads.download_names` reaches the Studio through `Studio.download_view`, covered in `test_studio`.
- `speech_takes` (what the three API speech routes share about one take) → `test_speech_takes` (asking once more after an answer without audio or an implausible take, a cut transfer, the check of single turns, the segments an error names, the billed answers across a resume), `test_speech`, `test_google_speech`, `test_elevenlabs_speech`, `test_episode_audio`, `test_studio`; `speech`, `google_speech`, `elevenlabs_speech`, `episode_audio` and `studio` import it
- `series_chain` (a series' remaining episodes written with overlap, D-293), `prompts/script_review_earlier.txt` → `test_series_chain` (the order of the stages, what a stopped or resumed series does with the runs ahead, the turns changed in an earlier draft and a real run of two episodes with the fake Claude Code CLI), `test_studio` (the job, its stop after an episode, the runs beside it, a worker that vanished), `test_story_agent`, `test_studio_automation`, `test_prompts`; it is asked by `runner.execute_stages` and `scripting.run_script` and reads `story_agent.drafts_replaced`, so a change to `script_pipeline`, `scripting`, `story_agent`, `studio` or `studio_worker` selects `test_series_chain` too; the page's lines are in the browser suite
- `spoken_forms` → `test_spoken_forms`, `test_audio`, `test_episode_audio`, `test_speech`; the cache-key rule shared with `qwen_worker` is pinned by `test_worker_cache`
- `storage` → `test_storage` for the `replace_file` and `read_text` retries; every other test module builds on the rest of it, so the full suite is the gate (see the table above). A run file that one research worker writes while another may read it (`budget.json`, `research_questions.json`) is read through `storage.read_text`; a raw `Path.read_text` there is a Windows race that `test_research_parallel` hits in about one run of three
- `transcription_check` → `test_transcription_check`; no recogniser is loaded by either suite
- `speech`, `voice_samples`, `qwen_worker`, `platforms` → `test_expression`, `test_keyed_requests`, `test_speech`, `test_speech_takes`, `test_voice_samples`, `test_parallel`, `test_setup_schema`, `test_studio`, `test_platforms`, `test_worker_cache`, `test_episode_audio`, `test_audio`, `test_google_speech`, `test_elevenlabs_speech`, `test_story_agent` (`speech.selected_audio`), `test_third_host`, `test_trial`
- `status_summary`, `research_status` → `test_status_summary`, `test_research_status`, `test_studio_progress`, `test_provider_pool`, `test_research_parallel`
- `call_folders` (a run's call folders in number order) → `test_studio_progress`; `research`, `question_budget`, `research_status`, `script_checks`, `status_summary`, `production_report`, `studio` and `studio_progress` import it, so their lines apply too
- `story_agent`, `data/story_agent_task.md`, `prompts/orientation_sheet.txt`, `prompts/orientation_check.txt`, `prompts/story_critique.txt`, `prompts/story_critique_followup.txt`, `prompts/story_review_repair.txt`, `prompts/script_review_corpus.txt`, `prompts/script_review_uncovered.txt`, and `Segment.source_refs` in `script_evidence`, `script_artifacts` and `publish_kit` → `test_series_chain`, `test_story_agent` (the outline, echo and length checks with the 95 % floor, the corpus citations and their receipts, the review's corpus sections, the task and the session's tools, a whole run written by a fake Claude Code CLI with its orientation sheet and critiques, the earlier episodes of the same outline, a revision from the published episode, a session billed to an Anthropic key, the series correction of a story run, a run begun with the writing prompt moving onto the agent's stages, in-order writing from an outline, the speaking rate, the starting library in the corpus, the editor's audience and hosts, a revision's own length and the lower floor of one shorter than its plan allows), `test_prompts`, `test_script_budget`, `test_scripting`, `test_episode_framing`; `script_pipeline` imports it, so the `scripting` line applies too; `script_artifacts.publish_scripts` and `publish_kit.run_evidence` import its `corpus_documents` and `library_documents`, so a change selects `test_publish_kit` too; the reader's revision length is in `test_studio` (`StudioHttpTests`) and the browser suite; `episode_audio` imports its `story_entry`, and the recording of an agent's episode is asserted in `test_story_agent`; a change to `scripting`, `script_pipeline`, `script_artifacts`, `script_checkpoints`, `script_budget` or `claude_code` selects `test_story_agent`; the Studio's outline page (episodes in order, the series review, revisions from its points) is in `test_studio` and the browser suite; every script test's agent is the fake CLI of `tests/script_fixtures.py` (`FAKE_AGENT`, `fake_agent`)
- `subscriptions` → `test_subscriptions`, `test_cli`, `test_provider_pool`, `test_run_budget` (a run on the key asks no quota), `test_studio_automation` (`subscriptions.logged_in`, the resume after a login)
- `studio_settings` → `test_studio` (`WorkspaceSettingsTests`), `test_text_selection`; `storage.load_project` reads it, so the `storage` line (the full suite) applies, and `speech`, `execution` and `studio_allowances` read their sections; the `web_search` section (`studio_settings.web_search`) is read by `studio` (key reminder, money-limit refusal) and `studio_worker` (new runs), so their line applies too; the settings page, its „Websuche“ choice included, is in the browser suite
- `studio_allowances`, `production_report`, and the restart when idle in `studio` → `test_studio_automation`, `test_studio`; the page side is in the browser suite. No test imports `production_report` directly; it is reached through `studio`, whose line applies as well
- `studio_text`, `locales/*.json` → `test_studio_text` (the catalogs' keys and placeholders, the language choice, the import guard and the code-text guard: every `AppError` code has `error.code.<code>` in both catalogs), `test_studio`, `test_studio_progress`, and the browser suite; the guard reads every module's `code="…"`, so adding, renaming or removing an `AppError` code in any module selects `test_studio_text` too
- `studio`, `studio_worker`, `studio_progress`, `studio_scripts`, `studio_messages`, `studio_trash` → `test_series_chain`, `test_expression`, `test_research_extension`, `test_studio`, `test_studio_automation`, `test_studio_progress`, `test_studio_scripts`, `test_studio_text`, `test_studio_trash`, `test_attachments`, `test_cli`, `test_core`, `test_parallel`, `test_platforms`, `test_provider_pool`, `test_research_parallel`, `test_research_plan_gate` (the plan approval route and the gated Studio resume), `test_research_resilience`, `test_setup_schema`, `test_speech`, `test_teaching`, `test_text_selection`, `test_question_research`, `test_run_budget`, `test_project_versions` (the `new_version` route and the version in the project list, cards and page), `test_publish_kit`, `test_third_host`, `test_downloads`, `test_trial`; `test_studio_trash` reaches `studio_trash` through the `studio` routes
- `teaching`, `teaching_research` → `test_teaching`, `test_teaching_research`, `test_episode_framing`, `test_scripting`, `test_run_budget`, `test_narration`
- The third host (D-179: `models.ThirdHost`, `host_roles_of`, `host_labels`; `cast.cast_note` and `host_roles`; `story_agent.task_text`'s cast; `script_checks.validate_script`'s `roles`; `script_advisories.partner_share`; `speech.AudioChoice.third_voice` and `for_hosts`, `selected_audio`; `google_speech.speaker_runs` and `passage_rule`; `elevenlabs_speech.run_elevenlabs_tts` with three voices; `studio.audio_own`'s third-voice check; `episode_audio.voices_line`) → `test_third_host`, which also runs a whole script run of three hosts and a Google recording with real FFmpeg; a change to any of these modules selects it besides their own lines
- `text_settings` → `test_text_selection`, `test_research_resilience`, `test_teaching_research`, `test_provider_pool` (defaults and the stage levels of `stage_effort`), `test_cost_estimate` (the catalog's models priced by `cost_estimate`), and `test_cli` for the doctor catalog line
- `trial` → `test_trial` (also `pla init --trial`); `storage.load_project` and `question_research` import it, so the `storage` line (the full suite) applies; the chat's trial key is in `test_studio`. The Studio's trial option (bootstrap facts, `Studio.create`) is in `test_studio`.
- `web_search`, `prompts/search_queries.txt`, `prompts/search_select.txt` → `test_web_search` (request, failure codes, key guards), `test_keyed_requests`, `test_provider_pool`, `test_research`, and `test_prompts` for the two prompts; `provider_pool` imports it, so the `provider_pool` line applies as well, and it uses `openrouter.NoRedirect` and `model_trace.redact`, so a change to either selects `test_web_search` too. `evals/web_search/run.py` compares it with a finished project's model searches by hand
- `evals/research_evidence/` → `test_evals`, which replays its frozen cases through the evidence gate; the script loads the package itself, so the raw list does not show it. When a change of `research_evidence`, `evidence_models`, `script_evidence` or `script_models` moves a case, the rule changed: the corpus gets a new version with the reason, never a silent relabel
- `scripts/ci_changes.py`, `scripts/test_map.py`, `scripts/test_shards.py`, `scripts/test_shards.json` → `test_ci_scripts`, which loads the scripts from their files. After adding, renaming or removing a test module, rewrite the shard weights from a full run, `python -m unittest discover -s tests --durations 0 > durations.log` then `python scripts/test_shards.py --weights durations.log`; a name of a removed module fails `test_ci_scripts`, a new one counts as the median until then
- `scripts/setup-qwen.py` → `test_qwen_setup`, which loads the script from its file, so the regenerated list does not show it. `scripts/setup.sh` and the launchers get `sh -n` in CI, the launchers also `test_platforms`; `scripts/setup-ffmpeg.ps1` runs on every Windows release leg

Regenerate the raw list from the repository root (Windows: `.\.venv\Scripts\python.exe scripts\test_map.py`):

```
python scripts/test_map.py
```

It reads `tests/test_*.py` with `ast` and counts a test module for a source module when it imports it
(`from podcast_automate.X import …`, `from podcast_automate import X`, `import podcast_automate.X`, also
inside a function) or patches it (`patch("podcast_automate.X.…")`). It prints one `module → tests` line
per module, then lists each module no test names with the importers that lead to tested modules and the
tests reached through them. `--check` compares that list with this section instead and fails on a module without a
line, a missing direct entry and a test module that no longer exists; the transitive entries stay curated by hand. The fixture modules are not read; editing one already selects the full suite.

## Rules for the tests themselves

- Expectations must be independently justified. Budget arithmetic is checked against what the fixture
  pipeline actually spends in `test_run_budget`, not against the constants in `script_budget.py`. When a
  stage gains a model call, update `STAGE_CALLS`; that test fails until you do.
- Business rules keep their tests through refactors. Do not delete a test because it is slow or rarely
  fails. When replacing one, name the retained protection in the commit message.
- Run-folder invariant: on a resume, only `budget.json`, `budget_projection.json` and the status record
  `run_manifest.yaml` (the runner stamps `updated_at`) may change. Every other file under `runs/<run_id>/`
  must stay byte-identical; `test_research_plan_gate` hashes the whole folder to check it.
- A research run started now assembles its dossier from the verified answers (prompt generation 3 and later; finding
  ids `task_definition__f_energy`) and, from generation 4, gets the story rules of plan, reader and review. Tests
  written for the composed dossier of older runs, and the fixtures the script, teaching and audio tests build on, pin
  generation 2 with `research_fixtures.composed_generation()`; a test of the default path leaves it unpinned.
- Every script run is written by the story agent (D-184). `ScriptProjectCase` patches
  `podcast_automate.claude_code.claude_command` with a fake Claude Code CLI (`tests.script_fixtures.FAKE_AGENT`) that
  writes `example_script` for the fixture's episode, else words that meet its length; a test that runs a script run
  outside it patches the same, so no real `claude` process starts. A model fake for a script run answers
  `StoryMaterial`, `OrientationSheet`, `OrientationReview` and `StoryCritique` through
  `tests.narration_fixtures.narration_response`.
- Model responses come from `patch("podcast_automate.<module>.CodexAdapter.structured")` and the helpers
  in `tests/*_fixtures.py`. The script fixture asserts `search=False`; supplementary research is patched at
  `script_pipeline.research_foundations`.
- Tests that call `configure_logging` must call `release_logging` or close the handlers before their
  temporary directory is removed.
- Every entry point resolves the project root once (`run_script`, `run_research`, `Studio`, `studio_worker.main`),
  and inner functions rely on it. A test that calls an inner function directly, or looks up Studio workers and jobs,
  resolves its temporary root in `setUp` (`Path(...).resolve()`); an 8.3 short `TEMP` on Windows otherwise breaks
  `relative_to` and the Studio's lookups.
- No sleeps, no network, no real model or speech calls, no GPU. Retrieval is patched at
  `podcast_automate.sources.download`.
- No real `codex` or `claude` process and nothing under `~/.podcast-automate`. Tests that reach the
  subscription rule set `PLA_SUBSCRIPTIONS_STORE` to a temporary path and patch
  `podcast_automate.subscriptions.codex_quota` and `claude_quota` (see `QuotaFakes` in
  `test_provider_pool`); adapter tests use the fake CLIs in `test_claude_code` and `test_subscriptions`.
- Never weaken a gate to get green: no retries, no skipped assertions, no relaxed expectations without a
  justified behaviour change.
