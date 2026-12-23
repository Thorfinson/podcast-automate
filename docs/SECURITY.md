---
title: Security
doc_type: security
status: current
last_reviewed: 2026-12-23
covers:
  - src/podcast_automate/google_speech.py
  - src/podcast_automate/studio.py
  - src/podcast_automate/studio_worker.py
  - src/podcast_automate/scripting.py
  - src/podcast_automate/story_agent.py
  - src/podcast_automate/research.py
  - src/podcast_automate/sources.py
  - src/podcast_automate/downloads.py
  - src/podcast_automate/storage.py
  - src/podcast_automate/attachments.py
  - src/podcast_automate/openrouter.py
  - src/podcast_automate/web_search.py
  - src/podcast_automate/provider_pool.py
  - src/podcast_automate/speech.py
  - src/podcast_automate/jev.py
  - src/podcast_automate/claude_code.py
  - src/podcast_automate/codex.py
  - src/podcast_automate/cli.py
  - src/podcast_automate/model_trace.py
  - src/podcast_automate/logs.py
  - src/podcast_automate/research_models.py
  - src/podcast_automate/script_checks.py
  - src/podcast_automate/qwen_worker.py
  - requirements-tts.txt
  - requirements-tts-windows.txt
---

# Security

Podcast Automate is a personal, local application: no external web host, no login to the Studio, no upload of
project files to a hosting service. How to report a vulnerability, privately through GitHub, is in the repository's
[security policy](../SECURITY.md) (why: D-158).

## Trust boundaries

Project files, original sources and research contexts are stored locally. Selected content leaves the computer only for
the processing you commissioned:

| What leaves the computer | To whom | When |
| --- | --- | --- |
| Prompts with the selected content: brief, chat messages, text of attachments and provided works, source sections, plans, scripts and reviews | OpenAI (Codex CLI, your ChatGPT subscription) or Anthropic (Claude Code CLI, your claude.ai login with any Claude subscription) | every text call the selection routes to that subscription, live web research included |
| The same prompts; web research only with the Perplexity search, as planning the queries and choosing among the results | OpenRouter and the model provider it routes to, billed to your API credit | only with an OpenRouter text model |
| The same prompts, live web research included | Anthropic (Claude Code CLI on your Anthropic API key), billed to your key | only with Claude on the API key (`claude_api`) |
| The planned search queries and their language filter, never the task's prompt or any source text | Perplexity (Search API), billed to your Perplexity key | only with the web search through Perplexity ([ARCHITECTURE](ARCHITECTURE.md#web-search-through-perplexity)) |
| The spoken text of approved scripts and of conversation samples | Google (Gemini API), billed to your Google key | only for a Gemini recording through Google or a new conversation sample |
| The spoken text of approved scripts and of voice samples | OpenRouter (Gemini TTS) | only for a Gemini recording through OpenRouter or a new Gemini voice sample |
| Reported gaps and corpus sections of the research | OpenRouter (Jev, TypeSafe) | only when the gap probe with Jev is on ([RESEARCH](RESEARCH.md#gap-probe)) |
| Requests for source documents; title or DOI lookups for free copies; the address of a page that is gone | the public servers of the sources; OpenAlex, Semantic Scholar and Europe PMC, and Unpaywall or CORE only when you set their contact address or key; the Internet Archive (archive.org, web.archive.org) for a page that is gone | during research ([RESEARCH](RESEARCH.md#pipeline)) |
| An episode's material (outline, story material, findings, cited sections, orientation sheet, brief), the published text of the episodes before it, for a revision the published episode and your feedback, and the research corpus sections the agent reads | Anthropic (Claude Code CLI): your claude.ai login, or your Anthropic API key, billed, when the run's text provider is `claude_api` | for every episode a script run writes or revises, whatever the run's text provider ([SCRIPTS](SCRIPTS.md#story-agent)) |
| Quota and login queries | the Codex app server (`account/rateLimits/read`) and `claude auth status` | before model calls, `pla doctor`, `pla quota` |

What never leaves the computer, or never gets in:

- **Keys never go into prompts.** A chat message or upload (name or text) containing a key stored in the Studio (the CORE key included), an
  OpenRouter key (`sk-or-…`), an Anthropic key (`sk-ant-…`), a Perplexity key (`pplx-…`) or a Google key (`AIza…`),
  and an OpenRouter prompt, a prompt of Claude on the API key, a Perplexity search query or Gemini text containing the
  key in use, are refused with `credential_in_prompt`; the editorial partner never sees a key.
- **No browser credentials.** Source retrieval uses no browser cookies or credentials. Each source address and each
  redirect must resolve to a public server (`sources.public_url`); an address in a private network is refused with
  `invalid_source_url`. The connection is then pinned to the checked addresses, without a second DNS lookup, so a
  rebound name cannot lead it to a private one; with a proxy from the environment the proxy resolves the name
  (why: D-217). Source servers are checked against the operating system's certificate store (D-197). A refused
  address is never fetched another way: the Studio lists it for you to open in your own browser (D-199), and its link
  is shown only for an http or https address.
- **No access log.** The Studio server logs no requests, only an unexpected failure with its path and error type,
  never the body.
- The Claude Code CLI runs with telemetry, error reporting and non-essential traffic off
  (`claude_code.claude_environment`; isolation: [ARCHITECTURE](ARCHITECTURE.md#text-provider-adapters)).
- An OpenRouter privacy setting (Zero Data Retention) that excludes the Gemini or Jev endpoint stops the run with
  `openrouter_privacy`; the application never changes it ([AUDIO](AUDIO.md#gemini-via-openrouter)).

## Studio access

- **Local by default.** The Studio server binds to `127.0.0.1` (port 8765) and is reachable only from this computer.
- **Home network on request.** `pla studio --lan` (on Windows **`Podcast-Studio-WLAN.cmd`**) listens on all
  interfaces, so that a device in your home network, such as a phone in the Wi-Fi, can use it
  ([STUDIO](STUDIO.md#using-it-from-a-phone)). Such a device can do everything there that it can do at the computer,
  without a login.
- **Outside addresses are refused.** Only this computer (loopback) and, in LAN mode, private or link-local addresses
  are served (`studio.client_scope`); any other address gets `forbidden`.
- **No foreign web page can steer the Studio,** locally or in the home network:
  - the server answers only under the address the device used to reach it: `127.0.0.1:<port>` or `localhost:<port>`
    locally, the computer's home-network address in LAN mode (the `Host` check also blocks a rebound domain);
  - a request from another `Origin`, or with `Sec-Fetch-Site: cross-site`, is refused;
  - every change needs the session key of the opened page (`X-Studio-Token`, new at every server start);
  - responses carry a same-origin Content Security Policy, `X-Content-Type-Options: nosniff`,
    `Referrer-Policy: no-referrer` and `Cache-Control: no-store`.
- **Error answers name files, never local folders.** Every request gets an answer, an unexpected error `500` with
  `processing_failed`, and no answer carries a path of the computer.
- **Unencrypted.** Plain HTTP, meant for your own Wi-Fi, not a public one. From outside the home the Studio is not
  reachable; that would need a VPN into the home network.
- **Firewall.** On the first LAN start the Windows firewall asks whether Python may be reachable in the network: allow
  only **„Private Netzwerke“** (private networks).

## Secrets and keys

### Subscription logins

- The application uses the official CLI logins (`codex login`, `claude auth login`); it reads no access tokens and
  builds no access of its own from CLI session tokens.
- For the subscription providers (`codex_cli`, `claude_code`, and both under `auto`) API-key logins are refused,
  because they would bill per call (why: D-109): Codex must be logged in with ChatGPT, Claude Code must report
  `authMethod: "claude.ai"`; anything else stops as `subscription_required`.
- Their CLIs are started without any variable that holds a credential (`codex.subscription_environment`), so they can
  only use the subscription login: the list is `key_store.SECRET_VARIABLES`, every key the Studio stores
  (`OPENROUTER_API_KEY`, `GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, `PERPLEXITY_API_KEY`, `PLA_CORE_API_KEY`,
  `ELEVENLABS_API_KEY`) plus `OPENAI_API_KEY`, `CODEX_API_KEY`, `GOOGLE_API_KEY` and `ANTHROPIC_AUTH_TOKEN`. The same
  list feeds `logs.scrub`, so a new kind of key cannot reach a child process or a log line through a list that forgot
  it. A Claude subscription call also drops the variables that send Claude Code to a cloud account or another
  endpoint, and its login must name Anthropic itself as the API provider (why: D-236;
  [ARCHITECTURE](ARCHITECTURE.md#claude-code)). `CLAUDE_CONFIG_DIR` stays untouched, because it holds the Claude login.
- Claude on your Anthropic API key (`claude_api`) is a separate, billed provider that uses the key and nothing else:
  its calls drop every variable that would outrank or redirect the key, receive the key as `ANTHROPIC_API_KEY`, and
  are discarded with `claude_api_auth_mismatch` when Claude Code reports that it used no API key (why: D-145;
  environment and check: [ARCHITECTURE](ARCHITECTURE.md#claude-code)). It runs no login check and never touches the
  subscription login.
- The quota store `~/.podcast-automate/subscriptions.json` never holds credentials. The login check keeps only whether
  you are logged in, the login method, the subscription type and the CLI version, no e-mail address or IDs.

### Keys in the credential store

Every key entered in the Studio (OpenRouter, Google, Anthropic, Perplexity, CORE, ElevenLabs) is kept across restarts
in the operating system's credential store (why: D-167):

- `pla studio` opens the store through the `keyring` package (`key_store.Vault`): on Windows the Credential Manager,
  on macOS the login keychain, on Linux the Secret Service. Each key is one entry under the service
  `podcast-automate` with its kind (`key_store.KINDS`: `openrouter`, `google`, `anthropic`, `perplexity`, `core`,
  `elevenlabs`) as the user name, encrypted with your login. You find and delete them there too (Windows:
  „Anmeldeinformationsverwaltung“ → „Windows-Anmeldeinformationen“ → „Generische Anmeldeinformationen“).
- At its start the server loads every stored key into memory (`Studio.load_stored_keys`); from there a key reaches a
  worker as before, through its standard input. **Remove key** („Key entfernen“) removes the entry as well.
- The settings page says where each key comes from: the store, this session only, or an environment variable of the
  server (`Studio.key_source`). A system without a store, or a store that refuses, keeps the keys in memory only, gone
  after a restart, and the page says so. A key that could not be stored is also removed from the store, so an older
  one cannot come back.
- Any program running under your account can read the store, as it can read your environment variables; the store
  protects the keys on the disk and from other accounts. A key entered from another device in the home network
  (`pla studio --lan`) crosses the network unencrypted: enter keys at the computer that runs the Studio.
- A Studio built by a test or by `make_server` without a store never opens the system's own.

### OpenRouter key in the Studio

- The key is entered on the **Settings** („Einstellungen“) page ([STUDIO](STUDIO.md#settings-page)) or in a hold
  card that asks for it, and serves OpenRouter text, Gemini audio through OpenRouter and Jev.
- It stays in the credential store and the local Studio server's memory and reaches a worker through its standard
  input, not through process arguments; it is stored neither in project files nor in browser storage.
- Without a store it must be entered again after a Studio restart, unless the server has `OPENROUTER_API_KEY` in its
  environment. **Remove key** removes only the key entered in the Studio, not that one.
- The key can be exchanged at any time; a rotated key needs no new run.
- A worker hands the key on only where OpenRouter is used: to a text job while it works with OpenRouter, to runs that
  use the Jev gap probe, to Gemini recordings and to new Gemini voice samples.

### Google key in the Studio

The Google key serves Gemini audio through Google and the conversation samples (why: D-138):

- It is entered under **Google key** („Google-Key“) on the settings page or in a hold card that asks for it, kept in the
  credential store and the Studio server's memory (or read from `GEMINI_API_KEY` in its environment), and handled
  like the OpenRouter key: standard input to a worker, never in project files or browser storage.
- A worker receives it only for audio, resume and the connection check; the conversation sample is spoken by the
  Studio server itself.
- Google's Gemini API terms distinguish unpaid use, whose requests Google may use to improve its products, from paid
  use, whose requests it does not (as known when this was written; not re-checked on 2026-10-06). The key's tier is
  set in Google AI Studio, not here.

### ElevenLabs key in the Studio

The ElevenLabs key serves recordings through ElevenLabs and the list of the account's voices (why: D-176):

- It is entered under **ElevenLabs key** („ElevenLabs-Key“) on the settings page or in a hold card that asks for it, kept in the
  credential store under the kind `elevenlabs` and the Studio server's memory (or read from `ELEVENLABS_API_KEY` in
  its environment), and handled like the Google key: standard input to a worker, never in project files or browser
  storage. A worker receives it only for audio, resume and the connection check.
- The Studio server itself asks ElevenLabs for the account's voices (`POST /api/elevenlabs/voices`, the token-guarded
  route, `elevenlabs_speech.account_voices`); the answer carries ids, names, labels and collections, no key.
- Every recorded character is billed to the ElevenLabs account's credits; the cache record keeps the credits each
  passage cost, never the key. A key pasted into the editorial chat is refused (`credential_in_prompt`), and
  `sk_` followed by hex digits is removed from traces and logs.

### Anthropic key in the Studio

The Anthropic key serves Claude on your API key (`claude_api`) and nothing else (why: D-145):

- It is entered under **Anthropic key** („Anthropic-Key“) on the settings page, in a hold card that asks for it or in the note
  **Anthropic key missing** („Anthropic-Key fehlt“), kept in the credential store and the Studio server's memory (or
  read from `ANTHROPIC_API_KEY` in its environment), and handled like the OpenRouter key: standard input to a worker,
  never in project files or browser storage.
- A worker hands it only to pools that run Claude on the key (`studio_worker.text_key`,
  `provider_pool.use_anthropic_key`): to a text job while it works with `claude_api`, and to the expression tags and
  the companion kit of such a run. A subscription call never receives it.
- Every call is billed to your Anthropic account; the run's [money limit](BUSINESS_LOGIC.md#money-limit) bounds what a
  run may spend.

### Perplexity key in the Studio

The Perplexity key serves the web search through Perplexity and nothing else (why: D-151):

- It is entered under **Perplexity key** („Perplexity-Key“) on the settings page, in a hold card that asks for it or in the note
  **Perplexity key missing** („Perplexity-Key fehlt“), kept in the credential store and the Studio server's memory
  (or read from `PERPLEXITY_API_KEY` in its environment), and handled like the OpenRouter key: standard input to a
  worker, never in project files or browser storage.
- A worker holds it for the pools of runs that search through Perplexity (`provider_pool.use_worker_key`); no text
  model, subscription or OpenRouter request ever receives it, only the search requests to Perplexity.
- Every search request is billed to your Perplexity account; the run's [money limit](BUSINESS_LOGIC.md#money-limit)
  bounds what a run may spend.

### CORE key in the Studio

CORE's free key serves the search for a free copy of a work whose own address refused the download, and nothing
else ([Blocked downloads](RESEARCH.md#blocked-downloads-free-copies-and-open-archives); why: D-167):

- It is entered under **CORE key** („CORE-Key“) on the settings page, kept in the credential store and the Studio server's
  memory (or read from `PLA_CORE_API_KEY` in its environment), and handled like the OpenRouter key: standard input to a
  worker, never in project files or browser storage; a chat message containing it is refused with
  `credential_in_prompt`.
- A worker holds it for the source search (`sources.use_core_key`); it outranks `PLA_CORE_API_KEY`. Only the title or
  DOI of the work goes to CORE.

### OpenRouter key on the command line

- `--api-key` without a value asks for the key hidden in the terminal. A key given as a value
  (`--api-key "YOUR_KEY"`) is refused unread with `invalid_request`, because it would stand in the process list and
  the shell history. (why: D-112)
- The alternative is `OPENROUTER_API_KEY`, which the OpenRouter adapter reads; a key entered hidden takes precedence.
  Without a secure terminal input the hidden prompt aborts instead of reading the key visibly; use the variable then.
- The Anthropic key of `claude_api` follows the same rules: `pla research`, `pla script` and `pla resume` take
  `--api-key` without a value, and the hidden prompt names Anthropic or OpenRouter after the run's provider; the
  alternative is `ANTHROPIC_API_KEY`, which the adapter reads when no key was entered. A value given to `--api-key` is
  refused naming both variables.
- The Perplexity key of `--web-search perplexity` has no option of its own: `pla research` and `pla script` read it
  from `PERPLEXITY_API_KEY`.
- Keys do not belong in `project.yaml`. The application writes them into no prompt, project or answer file.

### Keys on the wire

- OpenRouter text, Gemini speech and Jev requests keep the key in memory and in the `Authorization` header only, and
  follow no redirects (`openrouter.NoRedirect`). Gemini speech through Google sends its key only in the
  `x-goog-api-key` header, never in the URL, and follows no redirects either. ElevenLabs gets its key only in the
  `xi-api-key` header, follows no redirects, and an answer that contains the key is not used.
- A Perplexity search request keeps its key in the `Authorization` header only and follows no redirects
  (`openrouter.NoRedirect`); an answer that contains the key is not used (`credential_in_response`).
- Claude on the API key hands the key to the Claude Code process only in its environment, never as an argument; an
  answer or CLI output that contains the key is not stored (`credential_in_response`).
- A source fetch that carries a service key (CORE's free key) follows a redirect only on the same
  host and never from https to http (`sources.PublicRedirect`); otherwise it aborts with `source_download_failed`, so
  the key never reaches another server. (why: D-113)

### Credentials in traces, diagnostics and logs

- Before anything is stored, `model_trace.redact` removes the known keys and anything that looks like a credential
  (`sk-…`, `sess-…`, `pplx-…`, `AIza…`, `Bearer …`, values after `api_key`, `access_token`, `token`, `password` or `secret`): in the live
  trace `runs/<run_id>/model_trace.json` and in the tracebacks of failed stages and workers (`logs.record_failure`:
  `runs/<run_id>/failures/`, `<project>/studio/failures/`). Error messages and diagnostic files shown in the Studio
  replace each key the Studio holds, of all six kinds (`Studio.stored_keys`), with "[key hidden]" („[Key verborgen]“).
- `calls/call_*/diagnostics.json` keeps only sanitised technical diagnostics, no raw error messages, prompts, tool
  outputs or credentials. The one exception is a Codex failure the adapter cannot name (`codex_failed`): its
  `failure.json` and stop message carry Codex's own short reason, redacted by `model_trace.redact` and cut to 300
  characters (`codex.provider_message`; why: D-129). Likewise an OpenRouter refusal (HTTP 403, text and Gemini
  speech) keeps OpenRouter's own short reason in its stop message, without the key and at most 300 characters
  (`openrouter.refusal_reason`; why: D-132); `work_context.json` keeps a bounded selection of a call's inputs, without
  full prompts or source texts.
- The rotating log files `.studio/studio.log`, `<project>/studio/worker.log` and `<project>/logs/pla.log` (tracebacks
  included) and the terminal output of every `pla` process pass through `logs.scrub`: the keys the process knows (the
  Studio's stored keys, a worker's keys, a key typed after `--api-key`, all through `logs.add_secret`, and the value of
  every variable in `key_store.SECRET_VARIABLES`) are replaced whole, then the patterns of `model_trace.redact` apply.
  The tail of a crashed worker's error output, shown in the Studio under "Technical details" („Technische Details“),
  passes the same filter.
- Not filtered: a traceback that Python itself prints when a process dies outside its own error handling. A worker's
  stays raw in `<project>/studio/stderr/<job>.log` until a later job removes it once it is an hour old; a relaunched
  Studio's stays in `.studio/relaunch.log`. A credential in a format the patterns don't know is caught only if the
  process knows it. Log locations and rotation: [OPERATIONS](OPERATIONS.md#logs-and-diagnosis).
- Credentials do not belong in the Git repository; `.env` files and `projects/` are git-ignored.

## Local files

- **Local sources must lie inside the project folder.** Relative paths in `local_sources` refer to the project
  folder. A research run refuses an absolute path or one that leaves the folder before it starts, with
  `local_source_outside`; a script run with `invalid_request` (`scripting.local_source_paths`). To use such
  a file, copy it into the project folder or upload it in the Studio and adjust `local_sources` in `project.yaml`.
  (why: D-111)
- **The browser may only name files under the project's `inputs/`** in `local_sources`, the Studio's own uploads.
  Other entries come only from the `project.yaml` on disk and stay unchanged when the brief is saved
  (`studio.kept_local_sources`).
- **Uploads are copies** under names the server creates itself; the original files on your computer stay unchanged
  (storage, limits and formats: [STUDIO](STUDIO.md#attachments-and-provided-works)).
- **The story agent works in its run folder** (`runs/<run_id>/story/<episode_id>/`, the session's working
  directory; why: D-181), and its file tools reach nothing else (`story_agent.session_command`; why: D-270):
  - **Offered:** Read, Write, Edit, Glob, Grep and Bash. Every other tool, web search and web fetch included, is not
    offered; it runs with `--permission-mode dontAsk`, no MCP servers (`--strict-mcp-config`), no setting sources, no
    slash commands, no saved session and without Claude Code's auto memory (why: D-254).
  - **Allowed** (`story_agent.allowed_tools`): `Read(./**)`, which also decides for Glob and Grep, `Edit(./**)`, which
    decides for every tool that writes, and Bash for exactly the four command scripts, called as
    `python ../<episode_id>.commands/check.py` and so on. The scripts lie beside the folder and run with `python -P` in
    their own (why: D-222).
  - **Denied** on top (`story_agent.session_settings`): writing into the commands folder under any name. A denial
    outranks every permission.
  - **Restricted mode.** From Claude Code 2.1.293 on the session also gets `--restricted`, the CLI's own confinement of
    the file tools to the working directory after links are resolved (`story_agent.restricted_mode`); an older one runs
    with the rules above alone.
  - **Checked in code.** The run takes only `draft.json`, `outline.json`, `sources_used.json` and `plan.md` from the
    folder and checks the draft before it counts, with its own context in memory and after verifying the command
    scripts' checksums.

  A real session on 23 December 2026 (Claude Code 2.1.330 on Windows, restricted mode) tried 24 steps: the nine it needs
  worked, and all fifteen it must not take were denied, among them `..`, an absolute path, a link out of the folder and
  one into the commands, reading, Grep and Glob outside, another Python command, a redirect into a command script, `&&`
  and `$( )`. Versions before 2.1.330, the rules without restricted mode, and macOS and Linux are not tried. Until that
  day the file tools were allowed by name alone, which let a session read and write wherever the user can; the scripts'
  checksums were the only guard. This is a limit on a model's mistakes, not a sandbox against hostile code.

  The run writes the earlier episodes' published text into `earlier/` and, for a revision, the published episode into
  `published.json`. The session needs the claude.ai login (`authentication_required`), except in a run whose text
  provider is `claude_api`: there it runs on the Anthropic key, which reaches it only as `ANTHROPIC_API_KEY` in its
  environment, with the variables that would outrank or redirect the key removed
  (`claude_code.claude_api_environment`; why: D-184).
- **Artifact paths stay inside the project.** Every artifact path the Studio reads or serves, downloads included, is
  resolved inside the project folder; a path that leaves it is refused with `invalid_path` (`storage.inside`).

## Local Qwen's pinned packages

The local Qwen environment `.venv-tts` keeps the versions its package `qwen-tts` 0.1.1 pins in its own metadata,
`transformers` 4.57.3 and `accelerate` 1.12.0, with PyTorch 2.9.1 (on Windows AMD's ROCm 7.2.1 build,
`requirements-tts-windows.txt`; elsewhere `scripts/setup-qwen.py`). GitHub lists advisories for these versions. None
of them reaches the way the Qwen worker uses the packages (checked on 2026-11-10, GHSA-p9cj-vqc4-6qf6 on 2026-12-23;
why: D-202):

| Advisory | Package | What an attack needs | Why it does not apply |
| --- | --- | --- | --- |
| GHSA-29pf-2h5f-8g72 | transformers < 5.3.0 | a model whose `config.json` names another repository in `_attn_implementation_internal` | the worker loads one model, below, whose configs have no such field |
| GHSA-x9r9-c232-4q39 | transformers 4.49.0 to 5.8.1 | `load_custom_generate()` on a repository with a `custom_generate/` folder | never called; the model has no such folder |
| GHSA-fgcw-684q-jj6r | transformers < 5.5.0 | loading a LightGlue model | not a LightGlue model |
| GHSA-xrqw-3rrv-vx5w | transformers < 5.10.0 | `save_pretrained()` of a tokenizer or processor from a crafted repository | nothing is saved; the worker only loads and generates |
| GHSA-p9cj-vqc4-6qf6 | transformers < 5.25.0 | a running `transformers serve` that others can reach | the worker loads the model in its own process and never starts that server |
| GHSA-69w3-r845-3855 | transformers < 5.0.0rc3 | the `Trainer` resuming from a crafted `rng_state.pth` | no training |
| GHSA-4j2p-28q2-5m79 | accelerate ≤ 1.14.0 | a sharded checkpoint whose index points outside its folder | each part of the model is one `model.safetensors`, without a shard index |
| GHSA-63cw-57p8-fm3p | torch < 2.10.0 | `torch.load()` of a crafted `.pt` or `.pth` file | the model holds only `.safetensors`; `qwen-tts` calls `torch.load` only in its Gradio demo, which the worker does not run |
| GHSA-qfhq-4f3w-5fph, GHSA-rrmf-rvhw-rf47 | torch < 2.10.0, ≤ 2.12.1 | code already running on this computer that feeds crafted input to `torch.lstm_cell` or `torch.jit.script` | local only, and `qwen-tts` uses neither |

**The precondition: one official model at one commit.** The worker loads `Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice` from
Hugging Face at the commit `tts_revision` names, which both setup scripts set to
`85e237c12c027371202489a0ec509ded67b5e4b5` ([Pinned versions](OPERATIONS.md#pinned-versions)); without them there is no
`.venv-tts` and Qwen does not run, and the brief's own default, `main`, applies only then. It refuses a local model
folder (`USE_PINNED_HUGGINGFACE_MODEL`) and passes no `trust_remote_code`. Pointing `tts_model` or `tts_revision` at
another repository or commit gives up this precondition.

**Why not upgrade.** `qwen-tts` 0.1.1 is its latest release, and its main branch (last change 2026-03-17) pins the
same versions. It does not even import with a `transformers` that fixes the advisories: 5.10.0 and 5.22.2 fail with
`check_model_inputs() missing 1 required positional argument`, while 5.0.0 imports but fixes only one of them (tested
on 2026-11-10). AMD's newest Windows release, ROCm 7.2.1, ships PyTorch 2.9.1 only. On 2026-12-23 `qwen-tts` 0.1.1 was
still the latest, and a newer `gradio` does not fit either: 6.34.0 needs `huggingface-hub` 1.16 or later, `transformers`
4.57.3 one before 1.0. The alerts of 2026-11-10 are dismissed on
GitHub as "vulnerable code not used", with a link here; Dependabot opens a pull request when `qwen-tts` releases a new
version, which is when the pins are tried again (`.github/dependabot.yml` holds the other Qwen pins back).

## Source rights and privacy

What the current version implements:

- **Private learning only.** `export_context` is limited to `private_learning`. The application offers no public
  publishing workflow and grants no rights clearance for republication; an export never publishes anything.
- **Fixed rights labels.** Every imported source stores `license_status: unknown`, `allowed_usage: private_learning`
  and `private: true`: fixed labels, not adjustable rights or export blocks. Private scripts, show notes and audio may
  use these sources.
- **Quotes and paraphrases.** Paraphrase is the default; short quotes stay attributed to their source.
  - A composed dossier of older runs limits direct quotes to 25 words and attributed paraphrases to 150 words per
    source.
  - An assembled dossier holds all verified answers; there the episode script quotes each source at most 25 words
    verbatim (`script_checks.QUOTED_WORDS_PER_SOURCE`, `script_checks.quotation_errors`; counting:
    [SCRIPTS](SCRIPTS.md#script-review)). (why: D-110)
  - These limits do not replace a check of every later spoken wording for usage rights.
- **Companion kit.** The kit for podcast platforms (`publish_kit.py`, D-139) names sources only by title, authors,
  year and web address; an idea source and a local file path never appear in it. It publishes nothing: uploading it
  with an episode is your step, and so is the rights check above. The whole podcast's kit (D-165) follows the same
  rule for its source list, and its `transcript.md` holds the complete approved text of every episode, verbatim quotes
  included; publishing it puts every quote in writing, so the rights check covers the transcript as well.
- **AI marking.** Every exported episode MP3, voice preview and conversation sample says in its tags that it was made
  with AI, and the show notes, the listening sheet and the companion kit's description end with a transparency note
  (EU AI Act Art. 50; why: D-154; tags and wording: [Exports and listening sheet](AUDIO.md#exports-and-listening-sheet)).
  Whether note and tags satisfy Art. 50 for an intended public use has not been checked legally (see V-43).
- Transfers and credential handling: [Trust boundaries](#trust-boundaries), [Secrets and keys](#secrets-and-keys).
- **No PII redaction.** A general detection and removal of personal data is not implemented.

Planned before any public export ([PRODUCT](PRODUCT.md#roadmap)): adjustable rights states and export blocks, and a
redaction stage for personal content before model calls.
