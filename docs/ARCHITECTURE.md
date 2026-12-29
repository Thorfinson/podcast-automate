---
title: Architecture
doc_type: architecture
status: current
last_reviewed: 2026-12-25
covers:
  - src/podcast_automate/claude_code.py
  - src/podcast_automate/codex.py
  - src/podcast_automate/codex_stream.py
  - src/podcast_automate/openrouter.py
  - src/podcast_automate/web_search.py
  - src/podcast_automate/provider_pool.py
  - src/podcast_automate/call_activity.py
  - src/podcast_automate/process.py
  - src/podcast_automate/subscriptions.py
  - src/podcast_automate/models.py
  - src/podcast_automate/research_models.py
  - src/podcast_automate/script_models.py
  - src/podcast_automate/storage.py
  - src/podcast_automate/runner.py
  - src/podcast_automate/prompts.py
  - src/podcast_automate/prompts/
  - src/podcast_automate/studio_text.py
  - src/podcast_automate/content_text.py
  - src/podcast_automate/locales/
---

# Architecture

## In five minutes

A guided tour for a first change; each step links to the doc that owns the details.

1. **One topic becomes three kinds of run.** A *research* run turns the brief (`project.yaml`) into a verified dossier
   ([RESEARCH](RESEARCH.md)). A *script* run plans the series and has the story agent write and the reviews check each
   episode ([SCRIPTS](SCRIPTS.md), [TEACHING](TEACHING.md)). An *audio* run records one approved episode as one MP3
   ([AUDIO](AUDIO.md)). The [Overview](#overview) below draws how they connect.
2. **The person decides at three gates:** the research plan's limits, the table of contents, and each script before it
   is recorded ([BUSINESS_LOGIC](BUSINESS_LOGIC.md)). An automatic step acts only on an approval the person gave,
   in the Studio, with `pla approve` or in advance as a pre-approval.
3. **Every run is a folder of files.** `runs/<run_id>/` holds the manifest, each stage's checkpoints and each model
   call's record; a stopped run resumes stage by stage, and a checkpoint is reused only while its inputs, including the
   prompt's hash, are unchanged ([Run folder and manifest](#run-folder-and-manifest),
   [Prompts and versioning](#prompts-and-versioning)).
4. **The Studio is a thin local server** (`studio.py`) that starts one worker process per job (`studio_worker.py`)
   and serves one page (`web/app.js`); the `pla` command line runs the same pipeline in-process
   ([STUDIO](STUDIO.md)).
5. **Providers sit behind adapters:** text through `provider_pool.AdapterPool` (Claude Code, Codex, OpenRouter, with
   Perplexity as a search tool), speech through one module per route ([Text provider adapters](#text-provider-adapters)).
6. **Where to start reading:** `cli.py` for a command, `runner.execute_stages` for how a run proceeds, the run
   module named in [AGENTS.md › Layout](../AGENTS.md#layout) for a stage, and its tests from the
   [source-to-test map](../AGENTS.md#source-module-to-test-modules). Three rules hold everywhere: errors carry a stable
   `AppError` code, files are written through `storage`, and no test makes a real model call
   ([AGENTS.md › Conventions](../AGENTS.md#conventions)).

## Overview

```
Browser (web/app.js)
   │  HTTP, local only
   ▼
Studio server (pla studio · studio.py) ──── scheduler thread (resume, pre-approvals, audio queue, restart)
   │  one process per job
   ▼
Worker processes (studio_worker.py)            CLI commands (pla … · cli.py) run the same code in-process
   │
   ▼
Pipeline stages per run kind (runner.execute_stages)
   research → script → [series_review] → episode_audio
   │                                         │
   ▼                                         ▼
Text adapters (provider_pool.AdapterPool)    Speech: Qwen worker (.venv-tts), Gemini via Google
   claude_code · codex · openrouter            (google_speech) or via OpenRouter (speech),
   + Perplexity search (web_search)            ElevenLabs (elevenlabs_speech),
                                               then FFmpeg/ffprobe assembly
   │                                         │
   ▼                                         ▼
Project folder projects/<project>/  (project.yaml, studio/, research/, models/, episodes/, runs/, exports/, …)
```

The CLI and the Studio run one pipeline. Each piece of work is a run of one run kind with explicit, versioned stages,
recorded in a run manifest and resumable stage by stage. All state lives in files in the project folder or next to it;
there is no database and no external host. The `KnowledgeModel` is the shared content basis of the whole series.

## Pipeline stages and run kinds

| Stage | Task | Main output |
| --- | --- | --- |
| Topic planning | Narrow down the guiding question, record prior knowledge and desired depth | Topic brief and research plan |
| Research | Find sources, attribute people and works, detect gaps | Source candidates |
| Ingestion | Normalise, segment and de-duplicate sources and make them referenceable | Source index |
| Analysis and synthesis | Connect statements, evidence, prerequisites and counter-positions | Knowledge model and briefing |
| Series planning | Derive episodes from the path of understanding and topic coverage and estimate their duration | Series plan |
| Episode planning and script | Work out each episode thoroughly with the matching context | Episode plan, script, show notes |
| Quality review | Review single episodes and how they connect | Quality report |
| Audio and export | Speak, check and package approved scripts | MP3 episodes and companion files |

These stages are grouped into run kinds (`models.RunManifest.kind`). Three build on each other per project; a series
review and two probes complement them:

| Run kind | Command | Stages in the manifest | Covers |
| --- | --- | --- | --- |
| `research` | `pla research` | `discovery`, `retrieval`, `dossier`, `review`, `completeness`, `publish` | Topic planning, research, ingestion, synthesis up to the reviewed dossier |
| `script` | `pla script` | `planning`, `teaching`, `story`, `review`, `publish` (`scripting.STORY_STAGES`; a run begun before 2026-11-01 with `writing`, `narration` and `polishing`: [Runs begun before D-184](SCRIPTS.md#runs-begun-before-d-184)) | Compact knowledge model, series plan, each episode's story material and orientation sheet, scripts written by the story agent and their reviews |
| `series_review` | `pla series-review`, or the Studio | `review` | Review of a published script run, or of an outline's published episodes, as a series |
| `episode_audio` | `pla audio` | `expression`, `synthesis`, `assembly`, `publish` | Recording, assembly, checks and export of one episode |
| `text_probe` | `pla text-probe` | `codex_probe` | Technical text probe |
| `audio_probe` | `pla audio-probe` | `synthesis`, `assembly` | Technical Qwen probe |

The original sketch with separate commands `ingest`, `model`, `plan`, `check`, `render`, `export` and `run` was
replaced by these run kinds: source import and knowledge model belong to `research` and `script`, the checks run
inside the stages, and rendering and export together form `episode_audio` (why: D-002). See
[Commands](PRODUCT.md#commands) for the commands and [Run kinds and order](BUSINESS_LOGIC.md#run-kinds-and-order) for
when each run kind may start.

**Context per episode.** A long series is never requested in one complete script call. Each episode is written in a
session of its own that receives its relevant source sections, its outline entry and place in the series, the
findings it needs, its story material and the published text of the episodes before it
([What the session gets](SCRIPTS.md#what-the-session-gets)).

**Supplementary research** is possible when the gap probe finds unread sections for a gap an episode reads, or the
story material names a story its sections only point to ([Supplementary research](TEACHING.md#supplementary-research)).
New subject-matter content is first anchored in the knowledge model; the episode's material is then collected again.
Failed stages stay resumable.

**Determinism.** The flow, the schema checks and the reuse of saved results are deterministic. New model calls are
not promised to be reproducible word for word. A saved run must stay traceable from its frozen inputs and results and
must be exportable again.

## Processes

| Process | Started by | What it does |
| --- | --- | --- |
| Studio server | `pla studio` (`Podcast-Studio.cmd`, `.command`, `.sh`) | Serves the browser page and the local HTTP API (`studio.py`). One server per workspace: it holds the lock in `.studio/`. |
| Scheduler | A thread of the Studio server | Every `studio.SCHEDULER_INTERVAL_SECONDS` (30 s): resumes due runs, applies pre-approvals, starts queued recordings, restarts the server once nothing runs ([Stopping and resuming](STUDIO.md#stopping-and-resuming)). |
| Worker process | The Studio server, one per job: `python -m podcast_automate.studio_worker <project>` | Runs one job (conversation, research, script, recording, voice samples) from a request on stdin and keeps the computer awake while it runs. |
| Status monitor | A worker of a research or script job: `python -m podcast_automate.status_summary` | Writes the status briefs under `runs/<run_id>/status_reports/` ([Progress and telemetry](STUDIO.md#progress-and-telemetry)). |
| Model CLI | A text adapter, per call | `claude -p …` or an ephemeral `codex app-server` ([Text provider adapters](#text-provider-adapters)); stopped with its whole process tree when the job is stopped. |
| Story agent session | The script run's `story` stage, per episode | `claude -p` with Opus 5.6 in `runs/<run_id>/story/<episode_id>/`; its four command scripts run `python -m podcast_automate.story_agent <command>`, and the run answers its critique requests while it waits ([Story agent](SCRIPTS.md#story-agent)). |
| PDF parser | Source import: `python -m podcast_automate.pdf_text` | Parses one PDF in its own process, so a hung or crashing parse is one unreadable source. |
| Qwen worker | Audio stage: `qwen_worker.py` run with `runtime.tts_python` | Synthesises the segments in the separate PyTorch environment, usually `.venv-tts` ([Qwen](AUDIO.md#qwen)). |
| FFmpeg / ffprobe | Assembly | Mixing, measuring and encoding; found under `tools/ffmpeg/bin` or on `PATH`. |

Where each process logs is in [Logs and diagnosis](OPERATIONS.md#logs-and-diagnosis); how many jobs, episodes and
sub-questions run at once is in [Sequential or parallel](STUDIO.md#sequential-or-parallel).

## Text provider adapters

Codex CLI and Claude Code use their existing subscription logins (ChatGPT; claude.ai with a Claude subscription); OpenRouter is
the API alternative, and Claude Code also runs on your own Anthropic API key as the separate provider `claude_api`
([On the API key](#claude-code)). A run may also search the web through the Perplexity Search API instead of its
model's own tools ([Web search through Perplexity](#web-search-through-perplexity)). Per provider a small adapter with
the same contract wraps requests, structured outputs, validation, available usage metadata and errors:

```python
structured(prompt, output_type, directory, *, prompt_version, search=False) -> (output, metadata)
```

- **Strict schema.** The output contract becomes a strict JSON schema (`openrouter.strict_schema`: every property
  required, `additionalProperties: false`, no defaults), and the answer is validated against the Pydantic contract. A
  contract violation ends as `rejected_output`, a missing or unreadable answer as `invalid_model_output`; the files
  are listed under [Per-call records](#per-call-records).
- **Official logins only.** The application uses the official CLI logins and implements no access of its own with
  extracted session tokens; `codex.subscription_environment` removes the API-key variables from the CLIs' environment
  ([Secrets and keys](SECURITY.md#secrets-and-keys)). The one exception is `claude_api`, which gives Claude Code your
  Anthropic key instead of the login. Model and CLI version are recorded per call.
- **Search needs real tool events.** Search, retrieval and text extraction need real tool connections: the search tools
  of the chosen CLI backend, whose availability is checked by a real fetch. A model may not present sources it did not
  fetch as read evidence; inaccessible texts stay source candidates or documented gaps. Each CLI adapter, Claude on the
  API key included, writes the observed tool events to `search_events.json`; a research call without them is refused with
  `search_not_observed`, which the [adapter pool](#adapter-pool) repeats once. The OpenRouter adapter does not search. With the Perplexity search the pool runs the search
  requests itself and records them in `search_results.json` instead.
- **Time limits.** Each call has the absolute limit `runtime.text_timeout_seconds` (default 1800 s, see
  [Project brief](CONFIGURATION.md#project-brief)) and is stopped as hung after `process.STALL_TIMEOUT_SECONDS` (600 s)
  without output (`stall`); a hung call is not charged. On OpenRouter 600 s without a byte end the call as
  `openrouter_connection`; its keepalive comments count as output, since a model may reason that long without sending
  any of it, and the absolute limit is checked at each line, so a silent server passes it by at most those 600 s.
- **Provider text.** Every provider's JSON goes through `call_activity.whole_text`: surrogate halves split across
  chunks are joined, and a lone half becomes U+FFFD, since a lone surrogate passes pydantic but breaks `json.dump`,
  `write_text` and `digest` later.
- **Stopping.** `process.stop_process_tree` stops a call with its whole process tree; a tree that will not stop raises
  `worker_stop` instead of `TimeoutExpired`, and the call's own error is kept (`stop_quietly`). An unexpected error of a
  stage marks the stage and the run `failed` with `invalid_local_data` and a failure receipt before it propagates.

### Adapter pool

`provider_pool.AdapterPool` builds the adapter for every call of a run from the run's saved text choice. It applies
the provider rule ([Text providers and model selection](BUSINESS_LOGIC.md#text-providers-and-model-selection)), lowers
the level of capped stages (`text_settings.stage_effort`) and repeats a call once on the same provider after a stalled
stream (`stall`), a Claude answer in the wrong format (`claude_structured_output`) or a research call without an
observed web search (`search_not_observed`, since 2026-10-07: four such stops in the runs of September and October
2026, where a resume usually passed; why: D-155) (`provider_pool.REPEATED_ONCE`). The repeat is a second model turn.
Each decision leaves a receipt in the call folder ([Per-call records](#per-call-records)). A saved run binds the
adapter contract it started with (`openrouter.ADAPTER_VERSION` `openrouter.v1`, `claude_code.ADAPTER_VERSION`
`claude_code.v1`, `claude_code.API_ADAPTER_VERSION` `claude_api.v1`, and with the Perplexity search
`web_search.ADAPTER_VERSION` `perplexity_search.v1` as `web_search_version`); a newer adapter needs a new run
(`inputs_changed`).

For a provider billed to a key (OpenRouter, `claude_api`; `provider_pool.AdapterPool.attempt`) every attempt leaves a
row in the call folder's `billing.json`: `started` when it begins, replaced when it ends by `priced` (with the USD the
receipt or the failure's `billed_usd` names), `unpriced` (model work without a reported cost: a time limit, a stall, or
an ending the adapter marks `billed_unknown`, such as a CLI on the key that died without its result line) or
`free` (refused before any model work, such as a missing key). A killed worker leaves `started`; a repeat after a
stall or a wrong format adds a row in the same folder. A Perplexity search call adds one row per search request, and
`provider_pool.read_billing` also reads the rows its planning step keeps in `search_plan/`
([Web search through Perplexity](#web-search-through-perplexity)). `research.settle_call` counts the rows into the run
budget once per call ([Money limit](BUSINESS_LOGIC.md#money-limit); why: D-148). A `claude_api` failure never notes a block in the
subscription store. The pool hands the Anthropic key only to `claude_api` adapters (`provider_pool.use_anthropic_key`
holds a Studio worker's key, `provider_pool.text_key` picks the key a choice needs). It caps each `claude_api` call at
the money its run has left (`provider_pool.money_left`, from the `cost_limit_usd` that `research.reserve_call` notes in
`budget.json`; `ClaudeCodeAdapter.limit_to`). Under `auto`, a quota refusal hands its reset to the next choice
(`choose_subscription(refused=…)`), so the pause names it also while the extra-usage switch hides the stored block; a
prompt too large for Claude (`unfit`) waits for Codex's reset only, and stops with `prompt_too_large` when Codex is not
usable at all.

### Claude Code

`claude_code.ClaudeCodeAdapter`, verified against Claude Code 2.1.92 on 2026-09-19, 2.1.283 with Opus 5.5 on
2026-09-26 and 2.1.284 with Sonnet 5.5 on 2026-09-29; Haiku 5.5's entries come from the model catalog of 2.1.293
(2026-10-07), those of Opus 5.6 and Sonnet 5.6 from Claude Code's changelog and Anthropic's model list (2026-12-24),
both without a real call (see V-85). The measurements are in the
[Claude backend plan](specs/2026-09-19-claude-backend-plan.md).

- **Finding the CLI.** The adapter looks on `PATH`, then for `~/.local/bin/claude` (`claude.exe` on Windows). An npm
  shim (`.cmd`, `.bat`, `.ps1`) is never run through `cmd.exe`: the adapter runs the package's own program next to it
  (`node_modules/@anthropic-ai/claude-code/bin/claude.exe`; the package of an older version has `cli.js` instead, which
  `node` runs), else stops with `unsupported_claude_launcher`; a missing CLI stops with `claude_missing`. There is no
  project setting for the Claude path (why: D-013).
- **Login and version.** On the subscription, `claude auth status --json` must report `loggedIn`,
  `authMethod: "claude.ai"` (or `"oauth_token"` while `CLAUDE_CODE_OAUTH_TOKEN` holds the subscription's own long-lived token;
  `claude_code.subscription_login`) and an `apiProvider` of `firstParty` or none (`claude_code.FIRST_PARTY`), else the
  call stops with `authentication_required` or `subscription_required`; the same check holds in `check_login`,
  `subscriptions.claude_quota` and the story agent's `session_access` (why: D-236). On the API key there is no login
  check. `claude --version` must reach
  `MINIMUM_CLI_VERSION` (2.1.280) and the model's entry in `MODEL_MINIMUM_CLI` (`claude-sonnet-5-5`: 2.1.284,
  `claude-haiku-5-5`: 2.1.293, `claude-opus-5-6` and `claude-sonnet-5-6`: 2.1.354), else
  `claude_version` with the hint `claude update` (`claude_code.require_cli`). The story agent's sessions make the same
  check for their model, before the run's first paid call too (`story_agent.writer_cli`).
- **Invocation.** Per call:

  ```
  claude -p --output-format stream-json --verbose --include-partial-messages
         --json-schema <compact strict schema> --model <id>
         --permission-mode dontAsk --no-session-persistence --disable-slash-commands
         --strict-mcp-config --setting-sources "" --system-prompt <SYSTEM_PROMPT>
         --max-budget-usd 12 [--effort <level>] --tools ""
  ```

  Research calls use `--tools "WebSearch,WebFetch" --allowedTools "WebSearch,WebFetch"` instead of `--tools ""`. The
  prompt goes through stdin; the working directory is the empty call folder, so no project `CLAUDE.md` is read.
- **Isolation.** `--setting-sources ""` keeps out skills, MCP servers and settings files, and the short fixed
  `SYSTEM_PROMPT` replaces the CLI's coding-assistant prompt (why: D-011). `--bare` is not used: it switches off the
  subscription login and accepts only an API key. Measured with 2.1.92 on 2026-09-19: a `CLAUDE.md` with a marker
  line in the working directory was not read, and a personal `~/.claude/settings.json` with another model did not
  apply.
- **Environment.** It starts from `codex.subscription_environment` and sets `DISABLE_TELEMETRY=1`,
  `DISABLE_ERROR_REPORTING=1`, `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` and `CLAUDE_CODE_MAX_OUTPUT_TOKENS`: 128 000
  for the 5.5 and 5.6 models (`MODEL_OUTPUT_TOKENS`), else `MAX_OUTPUT_TOKENS`
  (64 000) (why: D-028). `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` keeps your own Claude Code notes out of every call and
  session, and calls and sessions out of them: story sessions had written six files there (review 2026-12-23).
  `CLAUDE_CODE_EFFORT_LEVEL` is dropped, since it outranks `--effort` and the receipts would name another level
  (`CALL_ENV_DROPPED`). `CLAUDE_CONFIG_DIR` stays untouched because it holds the subscription login. A subscription call
  also drops `CLAUDE_CODE_USE_BEDROCK`, `CLAUDE_CODE_USE_VERTEX`, `CLAUDE_CODE_USE_FOUNDRY`, `ANTHROPIC_BASE_URL` and
  `ANTHROPIC_AUTH_TOKEN` (`SUBSCRIPTION_ENV_DROPPED`; only `CLAUDE_CODE_OAUTH_TOKEN`, the subscription's own token,
  stays), so it never runs on a cloud account or another endpoint (why: D-236).
- **On the API key.** `ClaudeCodeAdapter(auth="api_key", api_key=…)` is the provider `claude_api` (why: D-145). It
  uses the given key, else `ANTHROPIC_API_KEY`, and stops without one with `anthropic_key_required`. Its environment
  is `claude_api_environment(model, key)`: the subscription environment above without `API_ENV_DROPPED`
  (`ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_BASE_URL`, `CLAUDE_CODE_OAUTH_TOKEN`, `CLAUDE_CODE_USE_BEDROCK`,
  `CLAUDE_CODE_USE_VERTEX`, `CLAUDE_CODE_USE_FOUNDRY`: variables that would outrank the key or send the call to
  another endpoint or account), plus `ANTHROPIC_API_KEY` set to the key. Invocation, isolation and checks are the
  same. After the call the adapter reads `apiKeySource` from the stream's `system/init` event; `"none"` means the call
  ran on a login instead of the key, and the answer is discarded with `claude_api_auth_mismatch` (`blocked`; the field
  is unverified, see V-29). A key in the prompt stops the call with `credential_in_prompt`, a key in the output with
  `credential_in_response`. The subscription path (`claude_code`, `claude_code.v1`) is unchanged.
- **Checks before the start.** A prompt longer than `prompt_limit(model)` is refused with `prompt_too_large`, neither
  started nor charged: `PROMPT_LIMIT_CHARS` (300 000 characters) for a `BASE_WINDOW_TOKENS` (200 000-token) window,
  scaled by `CONTEXT_WINDOW_TOKENS` (1 000 000 for the 5.5 and 5.6 models, so 1 500 000 characters). The schema
  travels as one command-line argument, and Windows accepts 32 767 characters per command line. Counting the line as
  Windows receives it (every `"` of the schema as `\"`), the adapter refuses a schema over `MAX_SCHEMA_CHARS` (30 000)
  or a line over `MAX_COMMAND_LINE_CHARS` (32 766) with `invalid_output_schema` (why: D-029).
- **Answer.** The stream ends with a `result` line carrying `structured_output`, which the CLI produces through a tool
  call `StructuredOutput` (`num_turns` 2). The call succeeds only with exit code 0, `subtype: "success"` and no
  `is_error`; the answer is then checked locally. Partial messages (`input_json_delta`) feed the live output;
  the CLI delivers no visible reasoning summaries.
- **Failures.** `classify_claude_failure` yields `claude_budget_cap`, `claude_quota_exhausted` (`waiting_for_quota`),
  `claude_output_limit` (`blocked`; a cut answer is never accepted), `authentication_required`,
  `claude_structured_output` or `claude_failed`. The order of its checks and what counts as a reached limit are in
  [Text providers and model selection](BUSINESS_LOGIC.md#text-providers-and-model-selection). On the API key the same
  causes get the billed provider's codes: a rate limit is `anthropic_rate_limit` (`waiting_for_quota`, never a
  subscription block), a refused key `anthropic_authentication` (`blocked`), and an account without credit
  `anthropic_credits` (`waiting_for_quota`; the CLI's category `billing_error`, else the words „credit balance“ or
  „billing“). The stream fields for these cases are unverified (V-31). Every failure on the key carries the money the
  call cost as `billed_usd` in its details and `failure.json`, or `billed_unknown` when the CLI reached the model and
  named no cost; one that ended before the CLI started its session bills nothing. The cost is read before the check for
  the key in the output.
- **Rate-limit events.** The stream carries `rate_limit_event` entries with `status`, `resetsAt` and `rateLimitType`
  (for example `five_hour`). The last one is stored as `rate_limit` in `metadata.json` and, for the subscription, in
  the quota store; a refused event gives the exact reset time of a block. `isUsingOverage` and `overageStatus` are kept as
  `using_overage` and `overage_status` where the CLI names them; nothing acts on them yet (see V-17). A weekly reset
  given as a date in the failure text ("resets Nov 18, 5pm", "Nov 18 at 5pm", "November 18, 5:00 PM") is read in local
  time; a date already past rolls to the next year.
- **Cost cap.** `--max-budget-usd` (`MAX_BUDGET_USD`, 12.0 per call) limits outliers; on the subscription the reported
  amount is an equivalent value, not a bill, on the API key it is money spent (recalibration: V-32). Measured with
  2.1.92 on 2026-09-19: the cap ends a call with subtype `error_max_budget_usd`, but only after the first model turn
  has run. A call on the key gets less when its run has less money left ([Adapter pool](#adapter-pool)); reaching that
  lower cap is the run's own stop `cost_limit_reached`, which a raise lets go on, not `claude_budget_cap`.
- **Search proof.** `search_events.json` is built from the `tool_use` blocks (`WebSearch` with a query is a search,
  `WebFetch` with a URL an opened page). A call counts as research when it has any such event or
  `usage.server_tool_use.web_search_requests` above 0; an opened page without a query counts too (why: D-047).

### Codex CLI

`codex.CodexAdapter` with the app-server transport (`codex_stream.run_app_server`); an `exec` transport remains for the
tests.

- **Finding the CLI.** `runtime.codex_executable` (default `codex`) is looked up on `PATH`, on Windows also as
  `~/.local/bin/codex.exe` and in the newest installed OpenAI extension of VS Code or VS Code
  Insiders. An explicit path stays authoritative. An npm shim is run with `node` and
  `node_modules/@openai/codex/bin/codex.js`, else `unsupported_codex_launcher`; a missing CLI stops with
  `codex_missing`.
- **Version.** For a model listed in `codex.MODEL_MINIMUM_CLI` (`gpt-6.3-astra`: 0.177.0, from Codex's own model list)
  an older `codex --version` stops with `codex_version` before the call; a version that cannot be read stops nothing.
- **Login.** `codex login status` must name a ChatGPT login and no API key; otherwise `authentication_required` or
  `subscription_required`.
- **One ephemeral app server per call.** `codex app-server --listen stdio://`, then JSON-RPC `initialize`,
  `config/read`, `thread/start` and `turn/start`. Model and reasoning level are passed explicitly to `thread/start` and
  `turn/start` (with `outputSchema`); the call uses the ChatGPT subscription, an ephemeral thread and the read-only
  sandbox without model fallback. The server's answer to `thread/start` is checked for provider `openai` and the
  requested model, so there is no silent model switch.
- **Overrides.** Unlike `exec --ignore-user-config`, the app server loads its base configuration, so the adapter
  overrides it per call: `web_search` `live` only for research, no project or developer instructions
  (`project_doc_max_bytes: 0`), shell, app, hook and agent features off, every configured MCP server disabled, and
  `model_reasoning_effort` when a level is set. Research calls pass a model set explicitly in `runtime.codex_model`;
  this was tested with Codex CLI `0.154.0-alpha.6.2`
  ([configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference),
  [CLI command reference](https://learn.chatgpt.com/docs/developer-commands?surface=cli),
  [app-server docs](https://learn.chatgpt.com/docs/app-server)). Interactive requests from the server (approvals,
  external tools, credential refresh) are refused and fail the call. Raw protocol payloads (prompts, account data, raw
  reasoning) are never kept.
- **Stream.** `item/agentMessage/delta` and `item/reasoning/summaryTextDelta` feed the live output (public reasoning
  summaries only), `webSearch` items become search events, and on `turn/completed` the final message is authoritative;
  deltas are display only. The server process is stopped after each call; when a turn did not complete, it is stopped
  before its input closes, so a server that stopped responding ends at the call's time limit. The output schema is
  made strict by the same `openrouter.strict_schema` as for the other adapters.
- **Failures.** `codex.classify_failure` maps the turn's `codexErrorInfo` (`usageLimitExceeded` or HTTP 429 →
  `quota_exhausted`, `waiting_for_quota`, with the reset parsed from "try again in …" or "try again at …";
  `unauthorized` or 401 → `authentication_required`), an unsupported schema to `invalid_output_schema` and anything else
  to `codex_failed`.
- **Quota without a model call.** `codex_stream.read_rate_limits` starts an ephemeral app server and sends
  `account/read` and `account/rateLimits/read` without a thread (time limit `subscriptions.QUERY_TIMEOUT`, 20 s).
  Verified with Codex CLI 0.154.0-alpha.6.2 on 2026-09-19: `account/read` returns `type: "chatgpt"` and `planType`,
  `account/rateLimits/read` the windows `rateLimits.primary` and `.secondary` (`usedPercent`, `windowDurationMins`,
  `resetsAt` in Unix seconds), `rateLimitReachedType`, `credits` (`hasCredits`, `balance`), `planType`,
  `spendControlReached` and `rateLimitsByLimitId`. Only public fields are kept, without IDs or e-mail; the read interval
  is in [Text providers and model selection](BUSINESS_LOGIC.md#text-providers-and-model-selection).

### OpenRouter

`openrouter.OpenRouterAdapter`; calls are billed to the OpenRouter credit.

- **Request.** A streaming POST to `openrouter.ENDPOINT` (`https://openrouter.ai/api/v1/chat/completions`) with
  [structured JSON-schema outputs](https://openrouter.ai/docs/guides/features/structured-outputs) (`response_format`
  of type `json_schema`, `strict: true`) and `provider: {"require_parameters": true, "sort": "throughput"}`: only
  providers that support every parameter, preferring high
  [token throughput](https://openrouter.ai/docs/guides/routing/provider-selection#provider-sorting) for longer texts.
  Actual speed depends on model, provider and load; the quality reviews still run in full. A selected level is sent
  as `reasoning: {"effort": <level>, "exclude": false}`
  ([reasoning tokens](https://openrouter.ai/docs/guides/best-practices/reasoning-tokens)). Redirects are never
  followed (`NoRedirect`). Live output uses [streaming](https://openrouter.ai/docs/api/reference/streaming).
- **Output limit.** `max_tokens` is `--max-output-tokens`, default `DEFAULT_MAX_OUTPUT_TOKENS` (32768) per call; a
  model with a smaller output limit needs a matching value, and too tight a limit can cut a complete episode text. A
  cut answer (`finish_reason: "length"`) ends as `openrouter_truncated`, any other unfinished answer as
  `invalid_model_output`; truncated, refused or invalid answers are never taken as finished text. Provider, model,
  token limit and adapter version are bound inputs of the run
  ([Runs, resume and input binding](BUSINESS_LOGIC.md#runs-resume-and-input-binding)).
- **Errors.** Raw provider messages are never exposed (`api_failure`); a refusal (403) keeps only OpenRouter's short
  reason, redacted and at most 300 characters (`refusal_reason`, why: D-132). Missing credit (402 `openrouter_credits`) and
  rate limits (429 `openrouter_rate_limit`) pause the run with `waiting_for_quota`; 401 `openrouter_authentication`,
  403 `openrouter_forbidden`, 400/404/413/422 `openrouter_request`, other statuses `openrouter_unavailable` and a
  broken connection or timeout `openrouter_connection` are saved as handleable errors, and `resume` reuses finished
  work. A dropped connection triggers no automatic repeated paid request. A key found in the prompt or the answer
  stops the call (`credential_in_prompt`, `credential_in_response`; see [Secrets and keys](SECURITY.md#secrets-and-keys)).
- **No search.** The adapter refuses `search=True` and model IDs with `:online` (`openrouter_search_unsupported`).
  With the [Perplexity search](#web-search-through-perplexity) the pool never asks it to search.

### Web search through Perplexity

`web_search.PerplexitySearch` is a search tool the pipeline calls itself, not a text model. A run uses it when its
saved selection names `web_search: "perplexity"` (why: D-151; who chooses it and what it costs:
[Research runs and their web search](BUSINESS_LOGIC.md#research-runs-and-their-web-search)).

- **Request.** A POST to `web_search.ENDPOINT` (`https://api.perplexity.ai/search`, following the
  [Search API reference](https://docs.perplexity.ai/api-reference/search-post) as read on 2026-10-07) with up to five
  queries (`MAX_QUERIES_PER_REQUEST`), `max_results` 10, `max_tokens_per_page` 300 and the planned languages as
  `search_language_filter`. The key is the one given to the pool (`AdapterPool(perplexity_key=…)`), else the Studio
  worker's (`provider_pool.use_worker_key("perplexity", …)`), else `PERPLEXITY_API_KEY`; it travels only in the
  `Authorization` header, and no redirect is followed (`openrouter.NoRedirect`). Each result keeps `title`, `url`,
  `snippet`, `date` and `last_updated`; repeated addresses and addresses other than http(s) are dropped.
- **Price.** `USD_PER_REQUEST` 0.005: 5 USD per 1,000 requests, read from third-party pages on 2026-10-07 and not
  checked against a bill (see V-35); a request with several queries counts once.
- **Errors.** A missing key stops with `perplexity_key_required`, 401 and 403 with `perplexity_authentication`, any
  other 4xx with `perplexity_request` (all `blocked`); 402 `perplexity_credits` and 429 `perplexity_rate_limit` pause
  the run with `waiting_for_quota`; a 5xx, a timeout or an unreadable answer is `perplexity_failed` (`failed`, a
  resume asks again). The key in a query stops with `credential_in_prompt`, in the answer with
  `credential_in_response`.

**The search call.** With the Perplexity search, `AdapterPool.structured(search=True)` runs `AdapterPool.searched`
instead of the model's own tools, in three steps inside one call folder:

1. **Plan.** The run's text model writes the queries (`prompts/search_queries.txt`, contract `web_search.SearchPlan`:
   1 to 10 queries and at most five ISO 639-1 languages, empty for any) as a call of its own in the subfolder
   `search_plan/`, prompt version `<original>.perplexity_queries`. The pool keeps at most ten queries for the
   discovery (`ResearchDiscovery`) and five for every other search.
2. **Search.** Perplexity runs them, five per request. Each request leaves a row in the call folder's `billing.json`
   (`provider: perplexity`, `priced` at `USD_PER_REQUEST`, or `free` when it failed), and `search_results.json`
   keeps the queries, the languages, every request (`queries`, `request_id`, `usd`, `elapsed_seconds`, number of
   results) and the merged results.
3. **Select.** The run's text model completes the original task from those results (`prompts/search_select.txt`,
   prompt version `<original>.perplexity`). Every candidate's address must be among the results, compared by
   `provider_pool.address` (scheme and host in lower case, no fragment, no trailing slash); otherwise the model is
   asked again with the invented addresses named, at most twice (`research_patches.MAX_REJECTIONS`), and then the call
   stops with `invalid_search_selection` (`blocked`).

The answer's `executed_queries` become the queries that ran, and `metadata.json` adds `search_provider: perplexity`,
`search_adapter_version`, `research_performed: true`, `observed_search_queries` and `web_search_requests` (the number
of queries). Both model steps go through the pool like any call, so an OpenRouter run answers them on OpenRouter and
needs no subscription. Only the planned queries and the language filter go to Perplexity, never the task's prompt or
any source text ([Trust boundaries](SECURITY.md#trust-boundaries)).

## Prompts and versioning

Prompts are separate text files under `src/podcast_automate/prompts/` with defined inputs (a JSON payload as the
last line), outputs (Pydantic contracts as strict JSON schema) and deterministic validation, composed by
`prompts.py`. Shared rule blocks (terminology, teaching standard, continuity, episode framing, evidence rules) are
placed before the task-specific instructions.

Every call carries a version tag in code, for example `story_review_repair.v4-limits`
(`script_pipeline.STORY_REPAIR_VERSION`). Checkpoints are bound to the hash of the complete composed prompt, so a
text change repeats only the affected calls ([Runs, resume and input binding](BUSINESS_LOGIC.md#runs-resume-and-input-binding)).
When the meaning of a prompt changes, the tag at the call site is bumped so receipts show which wording produced a
result.

The task families are: research search, with the Perplexity search split into planning the queries and selecting
from the results; question plan and scope check; reading decision and answer review per
sub-question; dossier composition with overall review and objection routing; series plan; story material;
orientation sheet with its check; supplementary research with its review; the story agent's critique; script review
with its scoped repair; the series review; expression tags; and the companion kits. The story agent's own
instructions are a document, not a prompt file (`data/story_agent_task.md`, `data/story_agent_revision.md`). Details
and the composition rules: [prompts/README.md](../src/podcast_automate/prompts/README.md).

## Languages

Each kind of text has its own language rule (why: D-152, D-153, D-156):

| Text | Language | Source |
| --- | --- | --- |
| What the Studio shows: its pages and the server's own messages | The interface language, German or English ([Interface language](CONFIGURATION.md#interface-language)) | The catalogs `locales/de.json` and `locales/en.json`, through `studio_text` |
| What a podcast's listeners and readers get: download and ZIP names, the export's README, transcript notice, show notes and listening sheet, the companion kits of an episode and of the podcast with its transcript, the series outline, `research_needed.md`, the readable research files, and the transparency note and MP3 comment of the AI marking (D-154) | The project's content language (`TopicBrief.language`), whatever the interface language | `content_text` |
| The command line: help texts, metavars, prints, the CLI's own messages and the doctor's own detail texts | English; codes and `--json` keys are unchanged | `cli`, `doctor` |
| Prompts, the pipeline's messages (the `AppError` texts of the run modules), run files, receipts and hashes | As they are, never translated; the English interface explains a pipeline message by its code (D-200) | The run modules; the code texts `error.code.<code>` in the catalogs |

**Interface language.** `studio_text.t(key, **params)` looks up a flat catalog key and returns a `Localized` string
that keeps its key, its parameters and its language; a plural value (`{"one": …, "other": …}`) is chosen by the
`count` parameter. A key missing in the active language falls back to English, then to the key itself, with one
warning. Both catalogs have the same keys (2,322 on 2026-11-15); `de.json` holds the German the Studio always showed, so
German output is unchanged. Only `studio*.py` and `production_report.py` import `studio_text`, which a test guards, and
`test_studio_text` also fails for a key nothing names.
The page loads its catalog from `GET /locale.js` (the active language over English, `Vary: Accept-Language`). A job
keeps the language it started in (`ui_language` in the worker's request and in `job.json`); a resume by the scheduler
takes the parked job's language, a queued recording the one stored when it was approved.

**Pipeline messages stay German.** A pipeline message is also model input, a receipt or part of a hash, so it is not
translated: the Studio receives it as it is, with its stable `code` and its language (`message_language`). The German
interface shows it as before. The English interface explains it by its code instead (D-200): every code an `AppError`
carries (each `code="…"` in `src/podcast_automate/*.py` and AppError's default `operation_failed`) has a short text
`error.code.<code>` in both catalogs, which the page shows where the German message would stand (`codeText` and
`foreignText` in `web/app.js`). The original stays under **Technical details** („Technische Details“), and a notice or
a queued recording's refusal quotes it after the text ("Original message (German, <code>): …"). A code without a text
falls back to `error.foreign` ("Refused (<code>)" and the original). `test_studio_text` fails for a raised code
without a text in either catalog and for a text whose code no module raises any more; it also reads the `error_code`
literals. Where the Studio must name a
cause in either language, the run carries it as data: the limit of a budget stop in the manifest
([Run folder and manifest](#run-folder-and-manifest)), the run limit that ended a sub-question's web search as
`block_cause` ([Run limits](RESEARCH.md#run-limits)) and an advisory's values as `params`
([Quality gates](QUALITY.md#quality-gates)). Pipeline messages that `pla status`, `pla quota` and `pla approve` print
keep their German wording too.

**Content language.** `content_text.TEXT` holds the fixed words per `de-DE` and `en-US`; any other language reads
German, as every file did before. Each renderer takes a required `language` keyword. A German project writes the same
files and names byte for byte as before, since a stage's outputs are hash-checked on resume (golden tests). Labels that
also reach a prompt, a report or a Studio message keep their German home: `research_quality.CRITERIA` and
`PROBE_LABELS`, `question_budget.SOURCE_LABELS` and `why_needed` in `research_needed.json`. The byte budgets of
download names were measured with the German words; where an English word is longer, that much comes off the title or
topic, so a name keeps its length (`downloads.longer_than_german`).

## Data contracts

The full contracts are being implemented step by step as validatable schemas. `pla schemas <folder>` exports the
implemented state as JSON schemas and is the authoritative list; currently there are 14 contracts: TopicBrief,
EpisodeScript, TextProbeOutput, RunManifest, ResearchDiscovery, SourceDocument, SourceIndex, ResearchDossier,
DossierReview, KnowledgeModel, SeriesPlan, EpisodePlan, ScriptReview and SeriesReview. The seven contracts of the
teaching design, the draft assessment and polishing went with them (D-184). Every
contract forbids unknown fields (`models.Contract`). The compact knowledge model takes over the evidenced findings
unchanged and references terms, mechanisms, examples and limits by their IDs. Series plan and scenes are
validatable. The sections below also describe the missing target scope, such as differentiated confidence and
evidence ratings and full series coverage ([Roadmap](PRODUCT.md#roadmap)). TopicBrief is described in
[Project brief](CONFIGURATION.md#project-brief).

### SourceDocument

Every source contains, in the target contract:

- `id`, `type`, `title`, `author`, `published_date`, `imported_at`, `language`, `url`,
- `license_status`: `owned`, `public_domain`, `open_license`, `permission_granted`, `unknown` or `restricted`,
- `allowed_usage`: `private_learning`, `internal_review`, `publishable_summary`, `publishable_quotes` or `no_export`,
- `private`: explicit exclusion from export,
- `reliability` with reasoning, relation to primary sources, conflicts of interest and access status,
- `text_hash` and `sections` with stable IDs, text and existing page or time marks,
- `quotes` with section reference and `max_export_words`,
- `uncertainties` about the source itself.

Implemented today (`research_models.SourceDocument`): `id`, `type` (`html`, `pdf`, `text`), `title`, `authors`,
`published_date`, `imported_at`, `url`, `final_url`, `language`, `reliability_note`, `uncertainties`, `raw_path`,
`raw_hash`, `text_hash`, `sections`, `extraction_coverage`, `source_type`, `date_basis` and `citation`. The rights
fields are fixed at `license_status: unknown`, `allowed_usage: private_learning` and `private: true`; they mark the
private workspace and are no per-source export block ([Source rights and privacy](SECURITY.md#source-rights-and-privacy)).

A source that was found but not imported stays a source candidate. Titles and search snippets are no evidence for
detailed subject-matter statements.

### KnowledgeModel

| Part | Required content (target) |
| --- | --- |
| `key_terms` | ID, definition and source references |
| `claims` | ID, statement, type, confidence and evidence entries with source section, strength and reasoning |
| `counterpoints` | ID, counter-argument or limit, source references and link to the affected claim |
| `dependencies` | Which terms or claims must be explained before others |
| `mechanisms` | Explanatory steps for a relationship with the related claim and term IDs |
| `examples` | Examples with references; invented illustrations are explicitly marked as hypothetical |
| `uncertainties` | ID, open question and reason, such as missing data, contradictory sources or unclear terms |
| `editorial_priorities` | Relevance for the guiding question, necessary prerequisites and content left out with reasons |

Source references use `source_id#section_id`. Every subject-matter claim has at least one evidence entry. Editorial
conclusions are marked as such and point to evidenced starting claims. Illustrative examples must not suggest
unevidenced facts.

Implemented today (`script_models.KnowledgeModel`): `research_run_id`, `topic`, `claims` (the dossier findings),
`key_terms`, `mechanisms`, `examples` and `counterpoints` as lists of IDs, `dependencies`, `uncertainties`,
`editorial_priorities`, `synthesis` and `source_assessments`.

### SeriesPlan

The series plan contains the guiding question, the desired depth, the content-justified number of episodes, the total
duration estimated from it, the overarching explanatory arc and an ordered list of episodes. A duration the user
explicitly asked for is recorded separately. Per episode at least:

- `episode_id`, number, title, its own central question and purpose,
- `target_minutes`,
- prerequisite episodes, terms and claims,
- terms, claims, mechanisms and examples to be newly explained,
- counter-positions and uncertainties covered,
- deliberately deferred questions with a later target episode or a justified exclusion,
- a question leading to the next episode; for the last episode a concluding synthesis.

A coverage matrix assigns every prioritised sub-question and every central claim to one or more episodes. Reuse is
justified as necessary deepening or a short recap (target scope). The implemented episode entries with core and
supporting findings are described in [Series plan](SCRIPTS.md#series-plan).

### EpisodePlan and script

An episode plan contains `episode_id`, `mode: deep_dive`, style profile, time budget, speaker roles and scenes. Every
scene has a function, a question, a target time, relevant knowledge-model IDs, explanatory steps and a transition.
Implemented today (`script_models.EpisodePlan`, `ScenePlan`): per scene `scene_id`, `title`, `question`, `purpose`
(`orientation`, `explanation`, `worked_example`, `limitation`, `synthesis`), `finding_ids` and `explanation_steps`;
mode, style profile, speaker roles, scene target time and transition are target scope.

The canonical `script.yaml` (`models.EpisodeScript`) contains `schema_version`, `episode_id` and ordered segments
with `segment_id`, `scene_id`, `chapter_id`, `speaker_id`, `text`, `knowledge_refs` and `pause_after_ms`.
`knowledge_refs` points to stable IDs of the knowledge model, which keeps the source references in the form
`source_id#section_id`. Pure transitions may do without a subject-matter reference. Source binding and the content
review check that the assignment is complete.

The spoken version consists of complete explanations. Directions and references are not spoken. `script.md`, the
transcript and the render jobs are generated from the same canonical state. Model-driven splits of long speaker
passages happen at sentence boundaries and stay traceable to the original segment. The audio timeline holds the
actually measured times; editorial chapter positions are only planned before rendering.

## Project folder layout

```
projects/<project>/
  project.yaml            brief and runtime settings (no credentials)
  style_notes.md          editorial notes
  studio/                 Studio state of the project: job, chat, outline, queue, a series' open runs, logs, fallback choices
  inputs/                 attachments and provided works
  sources/raw/, sources/processed/
  research/, models/      dossier, source index, series plan, knowledge model
  episodes/<ep>/          script.yaml, script.md, the story agent's plan, show notes, audio approval, publish descriptions
  reports/                quality reports
  runs/<run_id>/          manifest, checkpoints, model calls, budget, failures/
  exports/<ep>/<run_id>/  MP3, chapters, transcript, show notes, listening sheet, publish/ (companion kit)
  publish/                the whole podcast's companion kit: descriptions, sources, transcript of every episode
  cache/audio/            reusable audio segments
  probes/                 results of text-probe and audio-probe
  logs/                   log of single CLI commands
src/podcast_automate/
  prompts/                all model instructions as text files (see prompts/README.md)
  research.py, question_*.py            research: flow, sub-questions, synthesis
  scripting.py, script_pipeline.py      script run: preparation and stages
  series_chain.py                       a series' remaining episodes written with overlap
  narration.py                          story material and the scope of a repair
  story_agent.py                        the story agent: its folder, session, commands and critiques
  studio.py, studio_worker.py           local server and job processes
```

Log files are described in [Logs and diagnosis](OPERATIONS.md#logs-and-diagnosis), the files the Studio keeps next to
the projects in [Files outside the project](CONFIGURATION.md#files-outside-the-project).

The complete product runs from the topic brief to the audible series. Audio export is part of it; every run can end
with reviewable scripts before audio is generated. All paths are relative to the project folder:

| Required artefact | Purpose |
| --- | --- |
| `project.yaml` | Topic brief, prior knowledge, desired depth, focus and language |
| `research/research_plan.yaml` | Sub-questions, search strategy, coverage and research limits |
| `research/source_candidates.yaml` | Sources found, reasons for selection and access problems |
| `models/source_index.yaml` | Imported sources, sections, metadata, rights and hashes |
| `research/research_briefing.md` | Cross-source synthesis |
| `research/open_questions.md` | Open questions, contradictions and research gaps |
| `models/knowledge_model.yaml` | Terms, claims, evidence, dependencies, examples and uncertainties |
| `models/series_plan.yaml` | Content-justified number of episodes, order, topic coverage, overall arc and duration estimates |
| `episodes/<episode_id>/episode_plan.yaml` | Scenes, explanatory goals, required claims and transitions |
| `episodes/<episode_id>/script.yaml` | Canonical script with spoken text, directions and knowledge-model references |
| `episodes/<episode_id>/script.md` | Reading version generated from the canonical script |
| `episodes/<episode_id>/show_notes.md` | Sources, chapter overview and supplementary notes |
| `reports/research_quality.json`, `reports/script_quality.yaml` | Findings of the reviews per episode and for the whole series |
| `runs/<run_id>/run_manifest.yaml` | Versions, inputs, outputs, progress, approval state and available usage data |

Each stage's full outputs are listed in [Research outputs](RESEARCH.md#outputs), [Script outputs](SCRIPTS.md#outputs)
and [Exports and listening sheet](AUDIO.md#exports-and-listening-sheet).

After audio approval, every selected episode additionally gets an export folder `exports/<episode_id>/<run_id>/` with
`audio.mp3`, `chapters.json`, `transcript.md` and `show_notes.md` among other files; one MP3 per episode since
2026-10-04, and an episode recorded in parts before that has one `part_NN/` folder per part. During audio generation, `timeline.json` in the same folder records the
actually measured segment times and their mapping to script and chapters. Reusable audio segments are in
`cache/audio/`.

Raw sources are in `sources/raw/<run_id>/`, cleaned sections in `sources/processed/<run_id>/`, frozen per run. Run
folders hold input and output states and logs. The claim graph is part of the `KnowledgeModel`; an extra file with a
competing data state is not needed.

Run data, model weights and credentials do not belong in the Git repository: `pla init` writes a `.gitignore` with `*`
into every new project, and the repository's `.gitignore` excludes `projects/`, `runs/`, `cache/audio/`, `.studio/`,
`sources/raw/`, `.venv-tts/` and audio files.

## Run folder and manifest

Every run has a folder `runs/<run_id>/`; `runs/latest.json` names the project's last run, in a series being written the
first one not published ([Overlapping episodes](SCRIPTS.md#overlapping-episodes)).

**What a run records.** The manifest records run ID, creation time, pipeline and schema version, topic brief,
research limits, source and artefact hashes, prompt versions, models and settings used, and the output paths per
episode. It also records status and resume points per stage, episode and segment, warnings and errors, available
usage data, render times, cache hits, quality status, reviewed input hashes, and origin and scope of the audio
approval for concrete script states and episodes. Cost fields distinguish estimates from separately billed amounts;
they must not derive invented invoice amounts from subscription calls. Source texts and model answers are frozen in
the run as far as permitted, so later changes to online sources do not silently change the original run.

**Where it lives.** `run_manifest.yaml` (`models.RunManifest`) holds `schema_version`, `pipeline_version` (the pipeline
identity `podcast_automate.PIPELINE_IDENTITY`, `0.1.0`, which the input hashes of research runs and probes carry too;
it does not follow the release in `__version__`, so a release never stops an open run from resuming, D-206), `run_id`,
`kind`, `created_at`, `updated_at`, `project_hash`, `input_hash`, `status` (statuses:
[Runs, resume and input binding](BUSINESS_LOGIC.md#runs-resume-and-input-binding)), `audio_approved` and `stages` with
`status`, `attempts`, `outputs` and `error` (`code`, `message`, and in `details` for a quota pause the reset facts,
`runner.RETRY_DETAIL_KEYS`, and since 2026-10-07 for a `research_budget_exhausted` stop the limit it reached,
`{"limit": "model_calls"}` or `{"limit": "search_rounds"}`, `runner.LIMIT_DETAIL_VALUES`; every other stop keeps no
`details`). The Studio names a budget stop from this field, not from the German message, and shows it as `job.stop.limit`.
The rest sits next to it:

| File | Content |
| --- | --- |
| `project_snapshot.yaml` | The brief as it was when the run started |
| `inputs.json` | The bound inputs of a script or audio run |
| `script_request.json` | Script run: research run, episode, execution mode and the bound text choice (`text_generation`) |
| `research_request.json` | Research run: the bound text choice (when chosen explicitly), requirements, quality policy and seed corpus |
| `probe_request.json` | Text probe with a backend other than `codex_cli` |
| `budget.json`, `budget_projection.json` | Budget use and projection ([Budgets](BUSINESS_LOGIC.md#budgets)); a run billed to a key also keeps its money in `budget.json` (`billed_usd`, `priced_attempts`, `estimated_usd`, `unpriced_attempts`, `external_usd`, `settled`, `settled_external`, the limit of its last billed call `cost_limit_usd`, and while a story session runs its `session_grants`) and a `cost` block in the projection ([Money limit](BUSINESS_LOGIC.md#money-limit)) |
| `calls/call_NNN/` | One folder per model call (below) |
| `model_trace.json` | Shared ring buffer of the live output ([Progress and telemetry](STUDIO.md#progress-and-telemetry)) |
| `status_reports/` | Status briefs and their call metadata |
| `failures/` | Cleaned tracebacks of failed stages ([Logs and diagnosis](OPERATIONS.md#logs-and-diagnosis)) |
| `question_research/` | Work plan, reading steps and answer reviews of a research run ([Outputs](RESEARCH.md#outputs)) |

### Per-call records

Every model call has its folder `runs/<run_id>/calls/call_NNN/`. The number has at least three digits and more past
999, so every reader sorts the folders by number (`call_folders.numbered`: research, the question budget, the
production report, the script checks, the Studio, its progress, the status brief and the research status), never by
name, and no folder is ever renamed:

| File | Written by | Content |
| --- | --- | --- |
| `provider_choice.json` | Adapter pool | Provider, model, reasoning level, mode, reason and quota snapshots of the decision; `run_effort` when a stage cap lowered the level; `search`, `prompt_version`, `prompt_chars` |
| `provider_switch.json` | Adapter pool | A switch inside the call: `from`, `to`, `error_code`, `message`, `switched_at` |
| `stall_retry.json`, `format_retry.json`, `search_retry.json` | Adapter pool | Receipt of the one repeat after a stalled stream (`stall`), a Claude answer in the wrong format (`claude_structured_output`) or a research call without an observed web search (`search_not_observed`) |
| `prompt_size.json` | Adapter pool | Prompt length, limit and the provider left out for it |
| `billing.json` | Adapter pool | Only for a provider billed to a key: one row per attempt with `attempt`, `provider`, `model`, `prompt_version`, `started_at`, `state` (`started`, `priced`, `unpriced`, `free`), `usd`, `code` and `ended_at` ([Adapter pool](#adapter-pool)); with the Perplexity search also one row per search request (`provider: perplexity`) |
| `search_plan/` | Adapter pool | Only with the Perplexity search: the planning step's own call records (`response.json` with the planned queries, its `metadata.json` and, for a billed text model, its `billing.json`) ([Web search through Perplexity](#web-search-through-perplexity)) |
| `search_results.json` | Adapter pool | Only with the Perplexity search: queries, languages, every request (`request_id`, `usd`, `elapsed_seconds`, number of results) and the merged results with title, address, snippet and dates |
| `output_schema.json` | Adapter | The strict schema sent |
| `metadata.json` | Adapter | Provider, models, versions, usage, cost and search figures (below) |
| `response.json` | Adapter | The validated answer |
| `rejected_output.json` | Adapter | A parsed answer the contract rejected; it is model output like an accepted answer, and the call stays charged |
| `failure.json` | Adapter | Code, message, exit code, model, level, prompt version and CLI version of a failed call, never raw provider output or the prompt; with `rejected_output` the rejected fields; with `codex_failed` Codex's own short reason (`provider_message`, redacted, at most 300 characters) |
| `search_events.json` | CLI adapters | Observed search and open-page tool events |
| `diagnostics.json` | `call_activity.CallActivity` | Cleaned technical diagnostics, also after timeout or stop (times, request size, events, error categories such as connection, rate limit or answer format); no raw error messages, prompts, tool output or credentials |
| `activity.json` | `call_activity.CallActivity` | Public activity record of the call |
| `work_context.json` | `research_status.record_request` | A limited selection of the call's actual inputs (question, criteria, material) without full prompts or source texts |

`metadata.json` holds `provider`, `auth_mode` (`claude.ai`, `chatgpt` or `api_key`), `requested_model`,
`requested_reasoning_effort`, `prompt_version`, `usage` and the search figures (`research_performed`,
`web_search_requests`, `observed_search_queries`; with the Perplexity search also `search_provider` and
`search_adapter_version`), plus per adapter the CLI or adapter version, the reported model
(`actual_model`; for Claude the key of `modelUsage`), duration and, for Claude, `num_turns` and the last `rate_limit`;
never the `session_id`. The requested fields document the requested values, not a confirmation by the provider.
`reported_cost_usd` with `cost_basis` is the equivalent value a CLI reports; `separately_billed_cost` is an amount
billed separately, OpenRouter's reported USD cost and `null` for the subscriptions. A `claude_api` call records
`provider: claude_api`, `auth_mode: api_key`, `adapter_version: claude_api.v1`, Claude Code's `total_cost_usd` as both
`reported_cost_usd` and `separately_billed_cost`, `cost_currency: USD`, the CLI's `api_key_source`, and an English
`cost_basis` saying the amount is Claude Code's own estimate at API prices and the Anthropic Console bill is
authoritative. A missing cost means unknown cost, not free use; these metadata do not replace OpenRouter's or
Anthropic's billing.
