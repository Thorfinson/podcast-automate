---
title: Operations
doc_type: operations
status: current
last_reviewed: 2026-12-24
covers:
  - scripts/setup.sh
  - scripts/setup-ffmpeg.ps1
  - scripts/setup-qwen.ps1
  - scripts/setup-qwen.py
  - scripts/generate-voice-samples.py
  - src/podcast_automate/doctor.py
  - src/podcast_automate/logs.py
  - src/podcast_automate/platforms.py
  - src/podcast_automate/cli.py
  - src/podcast_automate/codex.py
  - src/podcast_automate/claude_code.py
  - src/podcast_automate/web_search.py
  - src/podcast_automate/qwen_worker.py
  - src/podcast_automate/runner.py
  - src/podcast_automate/studio.py
  - src/podcast_automate/studio_worker.py
  - pyproject.toml
  - requirements-tts-windows.txt
  - requirements-tts.txt
  - Podcast-Studio.cmd
  - Podcast-Studio.sh
  - Podcast-Studio.command
  - .github/workflows/release.yml
---

# Operations

Runbooks for this repository. Rules are in [BUSINESS_LOGIC](BUSINESS_LOGIC.md), traps in [GOTCHAS](GOTCHAS.md).

## Tasks

Commands run from the repository root. `pla` below stands for `.\.venv\Scripts\pla.exe` on Windows and `.venv/bin/pla`
on macOS and Linux. All commands: [Commands](PRODUCT.md#commands); in daily use the Studio guides through the steps.

| Task | How |
| --- | --- |
| Install | [Windows 11](#install-on-windows-11), [macOS and Linux](#install-on-macos-and-linux), then [the CLIs](#install-the-clis) |
| Start the Studio | `Podcast-Studio.cmd` (Windows), `Podcast-Studio.command` (macOS) or `sh Podcast-Studio.sh`; [Starting the Studio](STUDIO.md#starting-the-studio) |
| Update | [Update the Studio](#update-the-studio) |
| Try the whole pipeline small and cheap | The Studio's trial checkbox on a new project, or `pla init <project> --trial --language en-US` (a sample topic without `--topic`; German without `--language`); [Trial project](BUSINESS_LOGIC.md#trial-project) |
| Make a podcast again with the current pipeline | "Start a new version" („Neue Version anlegen“) in its overview card's ⋯ menu or `pla new-version <project>`; [New versions](STUDIO.md#new-versions) |
| Check subscriptions and quota | `pla doctor --skip-tts`, `pla quota`; [Check the subscriptions](#check-the-subscriptions) |
| Set the OpenRouter key | Studio key field, `--api-key` or `OPENROUTER_API_KEY`; [Secrets and keys](SECURITY.md#secrets-and-keys) |
| Run without a subscription | Claude Code with your Anthropic API key for everything, with a money limit; [Claude on your Anthropic API key](#claude-on-your-anthropic-api-key). The research alone also runs on an OpenRouter model with the Perplexity search; [Research with OpenRouter and Perplexity](#research-with-openrouter-and-perplexity) |
| Set or raise a run's money limit | Settings "Money limit per run in USD" („Kostengrenze je Lauf in USD“), the hold card's offer or `pla approve <project> --cost-usd N`; [Money limit](BUSINESS_LOGIC.md#money-limit) |
| Watch progress | `pla status <project>` in a second terminal; [Logs and diagnosis](#logs-and-diagnosis) |
| Resume a run | **Resume** („Fortsetzen“) or `pla resume <project> [--run-id <run_id>]`; [Runs, resume and input binding](BUSINESS_LOGIC.md#runs-resume-and-input-binding) |
| Raise a run's call limit | The hold card's offer or `pla approve <project> --model-calls N`; [Budgets](BUSINESS_LOGIC.md#budgets) |
| Accept a gap or retry a blocked sub-question | [Blocked sub-questions and decisions](RESEARCH.md#blocked-sub-questions-and-decisions) |
| Re-render one segment | [Re-rendering one segment](AUDIO.md#re-rendering-one-segment) |
| Restore a deleted project | **Trash** („Papierkorb“) on the overview; [Overview, navigation and hold cards](STUDIO.md#overview-navigation-and-hold-cards) |
| Set up local Qwen | `scripts/setup-qwen.ps1` on [Windows](#set-up-local-qwen-on-windows), `scripts/setup-qwen.py` on [macOS and Linux](#set-up-local-qwen-on-macos-and-linux) |
| Make a voice sample | `pla audio-probe <project> --approve-audio`; [Voice samples](#voice-samples) |
| Read logs | [Logs and diagnosis](#logs-and-diagnosis) |
| Run the tests | [AGENTS.md](../AGENTS.md) |
| Release a version | [Release a version](#release-a-version) |

## Install on Windows 11

Prerequisites: Python 3.12 or 3.13 from python.org (with its `py` launcher) and Git. Run the commands in PowerShell;
the virtual environment need not be activated.

```powershell
git clone https://github.com/Thorfinson/podcast-automate.git
cd podcast-automate
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\pla.exe --help
```

With Python 3.13 the first line is `py -3.13 -m venv .venv`. Then set up FFmpeg (below), install Claude Code and log
in ([Install the CLIs](#install-the-clis)), and log in to at least one subscription, or set up your Anthropic API key
or the OpenRouter and Perplexity keys ([Check the subscriptions](#check-the-subscriptions)). The scripts themselves
are written by Claude Code's story agent, which needs the Claude subscription's login or your Anthropic API key
([Calls and access](SCRIPTS.md#calls-and-access)).

The Studio creates projects itself, so the command line needs no project to start. On the command line, `pla init`
creates one, `--language` sets the language of the series (`de-DE`, the default, or `en-US`), and `--trial` makes it a
[trial project](BUSINESS_LOGIC.md#trial-project). A new project chooses its text provider automatically (Claude, else
Codex; `text_backend: auto`) wherever a command names no `--backend`:

```powershell
.\.venv\Scripts\pla.exe init .\projects\rainbow --trial --language en-US
.\.venv\Scripts\pla.exe init .\projects\energy-models --topic "Energy-based models from the ground up" --language en-US
```

Running `init` again never overwrites an existing project (`project_exists`). A project that will record with local
Qwen can name the Python of its Qwen environment with `--tts-python` (`.\.venv-tts\Scripts\python.exe` after
[Set up local Qwen on Windows](#set-up-local-qwen-on-windows), which can also set it later).

### FFmpeg

FFmpeg and ffprobe assemble the audio. `scripts/setup-ffmpeg.ps1` installs the project-local Windows x64 build 9.1
(gyan.dev's build, from its GitHub mirror `GyanD/codexffmpeg`; why: D-120) and checks its SHA-256. Windows 11 runs no
script under its default execution policy, so the call allows this one script for this one process
(`-ExecutionPolicy Bypass`, as the header of both `.ps1` scripts says); the policy itself stays as it is:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup-ffmpeg.ps1
$ffmpegBin = (Resolve-Path .\tools\ffmpeg\bin).Path
$env:PATH = "$ffmpegBin;$env:PATH"
ffmpeg -version
ffprobe -version
```

- The binaries live in `tools/ffmpeg/bin/` and are excluded from Git, so a fresh checkout needs the setup again; a
  second run over the same verified build downloads nothing.
- No system-wide PATH change is needed: `pla` and the Studio prepend `tools/ffmpeg/bin` of the current folder (the
  Studio: of its workspace) to their own PATH (`platforms.configure_path`).
- Run the two PATH lines in each new PowerShell window before you call `ffmpeg` yourself, run the tests or
  `scripts/generate-voice-samples.py`, or start `pla` from another folder. Without FFmpeg on PATH the audio
  integration tests are skipped locally, not failed; a CI leg checks FFmpeg first and fails without it
  ([AGENTS.md](../AGENTS.md)).
- Download source and checksum: [scripts/setup-ffmpeg.ps1](../scripts/setup-ffmpeg.ps1).

## Install the CLIs

The writer of every episode is a Claude Code session, so every installation needs the **Claude Code CLI**, logged in
to a Claude subscription or used with your own Anthropic API key. The **Codex CLI** is optional: it lets research and
reviews run on a ChatGPT subscription. Install both from their makers' official sources:

| CLI | Windows (PowerShell) | macOS and Linux |
| --- | --- | --- |
| Claude Code ([setup guide](https://code.claude.com/docs/en/setup)) | `irm https://claude.ai/install.ps1 \| iex` | `curl -fsSL https://claude.ai/install.sh \| bash` |
| Claude Code through npm (needs Node.js) | `npm install -g @anthropic-ai/claude-code` | the same |
| Codex (needs Node.js) | `npm install -g @openai/codex` | the same |

Then check the versions in a new terminal:

```sh
claude --version
codex --version
```

`claude --version` must show **2.1.354 or newer**: the story agent, which writes every script, runs on Opus 5.6. For
research alone the default Claude model, Haiku 5.5, needs 2.1.293. `codex --version` must show **0.177.0 or newer** for
the default Codex model, GPT-6.3 Astra ([versions per model](PRODUCT.md#models-and-levels-per-provider)).
`claude update` and `npm install -g @openai/codex@latest` bring them up to date. The logins follow in
[Codex](#codex) and [Claude Code](#claude-code), or, without a subscription,
[Claude on your Anthropic API key](#claude-on-your-anthropic-api-key). Where the Studio looks for both programs:
[Where the CLIs are found](#where-the-clis-are-found).

## Check the subscriptions

**Writing the scripts always needs Claude Code**, logged in with a Claude subscription, or on your own Anthropic API
key in a run whose text model is Claude on that key ([below](#claude-on-your-anthropic-api-key)). Research, planning
and reviews need one text access of any kind: that same Claude access, Codex CLI with a ChatGPT subscription, or an
OpenRouter key, whose research searches through Perplexity ([below](#research-with-openrouter-and-perplexity)).
Choice between the subscriptions and quota pauses:
[Text providers and model selection](BUSINESS_LOGIC.md#text-providers-and-model-selection); login rules:
[Subscription logins](SECURITY.md#subscription-logins).

### Codex

Install the Codex CLI ([Install the CLIs](#install-the-clis)) and log in with your ChatGPT account
([Codex login](https://learn.chatgpt.com/docs/auth)).

```powershell
codex login
.\.venv\Scripts\pla.exe text-probe .\projects\energy-models
.\.venv\Scripts\pla.exe status .\projects\energy-models
```

The text probe hands the topic to Codex (default `--backend codex_cli`) and expects validated JSON with possible
follow-up questions. It tests the connection, uses subscription quota and does no research. Result and usage metadata
go to `probes/text/<run_id>/` (`result.json`, `metadata.json`). When the quota is exhausted, the run is saved as
`waiting_for_quota` (exit code 2).

### Claude Code

Install Claude Code ([Install the CLIs](#install-the-clis)), then log in through claude.ai with `claude auth login`;
any Claude subscription's login is accepted, though a whole series uses much of a plan's quota. `claude auth status --json` must show
`authMethod: "claude.ai"`. An API-key login is refused for the subscription (why: D-109); a key is used only by
[Claude on your Anthropic API key](#claude-on-your-anthropic-api-key).

```powershell
claude auth login
claude auth status --json
.\.venv\Scripts\pla.exe quota
.\.venv\Scripts\pla.exe text-probe .\projects\energy-models --backend claude_code
```

The adapter is verified against Claude Code 2.1.92 (2026-09-19), 2.1.283 (2026-09-26) and 2.1.284 (2026-09-29),
its Haiku 5.5 entries against the model catalog of 2.1.293 (2026-10-07), and its options against 2.1.358 (2026-12-24)
(`claude_code.py`). Minimum CLI version per model: [Providers and models](PRODUCT.md#providers-and-models).

### Claude on your Anthropic API key

Without a subscription, Claude Code can run on your own Anthropic API key (`claude_api`; why: D-145). Every call, web
research included, is billed to your Anthropic account:

1. Install Claude Code ([Install the CLIs](#install-the-clis), the same minimum versions); no `claude auth login` is
   needed.
2. Give the key to the Studio under **Anthropic key** („Anthropic-Key“) on the settings page (kept in the credential store),
   or set `ANTHROPIC_API_KEY` in the environment of the Studio or of `pla`; `pla research`, `script` and `resume` also
   ask for it hidden with `--api-key` ([Anthropic key in the Studio](SECURITY.md#anthropic-key-in-the-studio)).
3. Set a money limit: **Money limit per run in USD** under "Limits" on the settings page, or
   `research_limits.cost_usd` in `project.yaml` outside a Studio workspace. A billed run without one does not start.
   What a run and a whole series cost: [Money limit](BUSINESS_LOGIC.md#money-limit).
4. Choose one of the three presets "Haiku 5.5 · xhigh · Anthropic API key" („Haiku 5.5 · xhigh · Anthropic-API-Key“),
   "Sonnet 5.6 · high · Anthropic API key" („Sonnet 5.6 · high · Anthropic-API-Key“) or "Opus 5.6 · high · Anthropic
   API key" („Opus 5.6 · high · Anthropic-API-Key“) on the settings page, or `--backend claude_api` on the command line
   (Haiku 5.5 at `xhigh` unless `--model` and `--reasoning-effort` say otherwise; why: D-166).

```powershell
.\.venv\Scripts\pla.exe doctor --skip-tts
.\.venv\Scripts\pla.exe research .\projects\energy-models --backend claude_api --api-key
.\.venv\Scripts\pla.exe approve .\projects\energy-models --cost-usd 300
```

`pla approve --cost-usd` raises the limit of the project's last run. Check the bill in the Anthropic Console: the
amounts the application counts are Claude Code's own estimate ([GOTCHAS](GOTCHAS.md#subscriptions-and-providers)).

### Research with OpenRouter and Perplexity

An OpenRouter model can do the whole research without any subscription and without Claude Code, when the run searches
the web through Perplexity's Search API (why: D-151). In a script run it plans, prepares and reviews, but **it does not
write**: Claude Code writes the episodes, and an OpenRouter run starts it on your Claude subscription, never on an
Anthropic key. Without that login a script run stops before its first paid call (`authentication_required`). If you
have no subscription, do the research here and start the script run with `--backend claude_api`
([above](#claude-on-your-anthropic-api-key)). OpenRouter bills the model calls, Perplexity every search request:

1. Give the Studio the **OpenRouter key** („OpenRouter-Key“) and the **Perplexity key** („Perplexity-Key“) on the settings page (kept in the
   credential store), or set `OPENROUTER_API_KEY` and `PERPLEXITY_API_KEY` in the environment of the Studio or of
   `pla` ([Perplexity key in the Studio](SECURITY.md#perplexity-key-in-the-studio)).
2. Set a money limit (**Money limit per run in USD**, as above); it covers the OpenRouter calls and the
   Perplexity requests together.
3. Choose an OpenRouter preset under "Text model" („Textmodell“) and **Through Perplexity** („Über Perplexity“) under
   **Web search** („Websuche“) on the settings page, or `--backend openrouter --model … --web-search perplexity` on the
   command line.

```powershell
.\.venv\Scripts\pla.exe research .\projects\energy-models --backend openrouter --model deepseek/deepseek-v4.1-flash --web-search perplexity --api-key
.\.venv\Scripts\pla.exe script .\projects\energy-models --backend openrouter --model deepseek/deepseek-v4.1-flash --web-search perplexity --api-key
```

The second command needs `claude auth login` as well. `--api-key` asks for the OpenRouter key hidden; the Perplexity
key comes from `PERPLEXITY_API_KEY`. A resume keeps the run's web search. `pla doctor` shows the key in its
`openrouter_text` line and whether scripts can be written in its `story_writer` line, and calls the installation not
ready without the latter; its `perplexity_search` line only says whether a Perplexity key is set. Whether the
Perplexity search finds sources as good as a model's own search is still open (V-36).

### Quota and installation check

`pla quota [<project>]` makes no model call. It shows the Codex window in percent with its reset time and the Claude
state (login, and a noted block if there is one); with a project it uses that project's `runtime.codex_executable`.

`pla doctor [<project>] [--skip-tts]` checks without a model call:

- Python and operating system,
- the age of the model and voice catalogs, with their verification date (informational; a stale catalog never blocks
  work),
- `ffmpeg` and `ffprobe` on PATH,
- the Codex and Claude logins and the quota of both subscriptions,
- Claude on the API key (`claude_api`): `ANTHROPIC_API_KEY` is set and Claude Code is recent enough; it makes no
  model call, so whether Anthropic accepts the key shows only at the first billed call,
- whether scripts can be written (`story_writer`): the Claude login or Claude on the API key above is usable,
- an OpenRouter key for text (`openrouter_text`): whether `OPENROUTER_API_KEY` is set; it makes no request,
- the web search through Perplexity (`perplexity_search`, informational, never blocks readiness): whether
  `PERPLEXITY_API_KEY` is set; it makes no request,
- without `--skip-tts`, the Qwen environment set in the project (default settings without a project; see
  [Set up local Qwen on Windows](#set-up-local-qwen-on-windows)).

Without `--json` it prints one line per check, `OK` or `MISSING`, then its name and its detail, in English except
where a detail is a message of a pipeline module (why: D-156).
The installation is ready when every technical check passes, scripts can be written, and at least one text access is
usable: a subscription login, Claude on the API key or an OpenRouter key (`doctor.readiness`, `doctor.TEXT_ACCESS`).
With Codex or OpenRouter alone it is not ready, although research works. `--skip-tts` skips only local Qwen, for
example when you record with Gemini. `doctor` produces no audio; research needs a subscription, Claude on the API key
or, with an OpenRouter model, the Perplexity search, whatever the audio provider. In the Studio, "Check connections"
(„Verbindungen prüfen“) also counts the keys entered on the settings page.

### Where the CLIs are found

`codex` and `claude` are looked up on `PATH`, then in `~/.local/bin`; on Windows, Codex also in the newest OpenAI
extension of VS Code or VS Code Insiders ([Text provider adapters](ARCHITECTURE.md#text-provider-adapters)). A path in
`runtime.codex_executable` always wins. So a Codex that works in a terminal but is missing from the `PATH` of a
double-clicked Studio needs no reinstall; its ChatGPT login is checked separately. After a detection error is fixed,
**Resume** continues the saved job; a draft table of contents still waits for your review before the scripts are
written.

On macOS and Linux, the Studio starter and `scripts/setup.sh` also add `~/.local/bin`, `/opt/homebrew/bin` and
`/usr/local/bin` to `PATH`.

## Install on macOS and Linux

The browser Studio uses the same flow and project files on every platform; Python, FFmpeg and Claude Code (and Codex,
if you use it) are installed on each computer ([Install the CLIs](#install-the-clis)). Recording through Gemini or
ElevenLabs needs only that route's key on the settings page (the Google key for Gemini through Google, the default
Gemini route; the ElevenLabs key; or the OpenRouter key for Gemini through OpenRouter), not local Qwen.

The controller needs Python **3.12 or 3.13** and `ffmpeg` and `ffprobe` on PATH. Get the code and run the commands in
its folder:

```sh
git clone https://github.com/Thorfinson/podcast-automate.git
cd podcast-automate
```

On macOS with Homebrew:

```sh
brew install python@3.12 ffmpeg
sh scripts/setup.sh
sh Podcast-Studio.sh
```

Afterwards **Podcast-Studio.command** can be double-clicked in the Finder; the setup sets the execute permissions, and
the starter covers the Homebrew paths of Apple Silicon and Intel Macs.

On Ubuntu 24.04 or a comparable distribution with Python 3.12 or 3.13:

```sh
sudo apt update
sudo apt install python3 python3-venv ffmpeg
sh scripts/setup.sh
sh Podcast-Studio.sh
```

On other distributions, install Python, the venv module and FFmpeg with the package manager. The setup takes
`python3.13`, else `python3.12`, else `python3`, and warns when that Python is newer than the tested 3.12 and 3.13;
choose a specific one with, for example, `PYTHON=python3.13 sh scripts/setup.sh`. The setup never changes an existing
virtual environment that belongs to another system; it stops with a message. Both setup scripts print English.

`sh Podcast-Studio.sh` passes options such as `--port 8766` or `--no-browser` on to the Studio
([Starting the Studio](STUDIO.md#starting-the-studio)); the server stays bound to this computer
([Studio access](SECURITY.md#studio-access)).

A check without a local Qwen worker ([what it checks](#quota-and-installation-check)):

```sh
.venv/bin/pla doctor --skip-tts
```

The test suites cover the Unix starters, platform paths, device selection, process trees and trash and restore. CI
runs them on Linux for every pull request and push to `main`; macOS and Windows run on every release and in the
release workflow's dry run, started by hand (why: D-209; [Release a version](#release-a-version)).

## Set up local Qwen on Windows

The application runs its own Qwen process in `.venv-tts`. The Lemonade installation 10.6.0, checked on 2026-09-13,
offers Kokoro as its TTS backend but has no Qwen3-TTS entry in its model catalog or recipes, so a running Lemonade
server does not provide this Qwen environment; the setup below uses the project's own worker (why: D-115).

Prerequisites: the controller installed in `.venv`, a project created with `pla init`, and a Radeon driver suitable for
AMD PyTorch. The target computer has Windows 11 Pro, an RX 9070 XT and driver 32.0.31041.1004 of 2026-08-17.
[AMD installation guide and driver requirements](https://rocm.docs.amd.com/projects/radeon-ryzen/en/latest/docs/install/installrad/windows/install-pytorch.html)

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup-qwen.ps1 -ProjectDir .\projects\energy-models
```

The setup:

- installs Python 3.12.14 with `uv` under `tools/python/` when needed and creates `.venv-tts`,
- installs the AMD wheels and Qwen from `requirements-tts-windows.txt`,
- checks package dependencies (`pip check`), the Qwen import and a BF16 calculation on the GPU,
- downloads `Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice` with its speech tokenizer into the normal Hugging Face cache under
  `%USERPROFILE%/.cache/huggingface/hub/`,
- sets the TTS Python, the model, the pinned model revision, `cuda:0` and `eager` in the chosen `project.yaml`,
- keeps the original project brief as `reports/project-before-qwen.yaml` and writes the environment report
  (`reports/qwen_environment.json`) and the installed package versions (`reports/tts-requirements-installed.txt`).

The downloads come to several gigabytes; binaries, virtual environments and model weights do not belong in the Git
repository. The setup starts no audio generation and keeps existing voices and other topic settings; old text
runs and their artefacts stay saved.

The separate Python 3.12 environment follows the
[Qwen environment recommendation](https://github.com/QwenLM/Qwen3-TTS#environment-setup) (why: D-114).

### Pinned versions

| Component | Version / setting |
| --- | --- |
| TTS Python | 3.12.14 |
| PyTorch / Torchaudio | 2.9.1+rocm7.2.1 |
| ROCm SDK | 7.2.1 |
| Qwen package | qwen-tts 0.1.1 |
| Transformers | 4.57.3 |
| Model | Qwen3-TTS-12Hz-0.6B-CustomVoice |
| Model revision | `85e237c12c027371202489a0ec509ded67b5e4b5` |
| Voices in the pilot | Ryan and Serena, language German |
| Device / attention | `cuda:0` / `eager` |

Other pins (torchvision, accelerate, huggingface-hub, gradio): `requirements-tts-windows.txt`. GitHub's advisories
for these pins and why they stay: [SECURITY](SECURITY.md#local-qwens-pinned-packages). The model and its calls
follow the [Qwen documentation](https://github.com/QwenLM/Qwen3-TTS). No FlashAttention installation is required. With
this AMD PyTorch build, the `cuda` device name is the interface used.

### Device, model and first check

The model and the voices Ryan and Serena from the table are preset for the first sample; the listening test decides
whether they fit. With `cuda:0`, a missing GPU is an error; only `auto` falls back to MPS or CPU
(`qwen_worker.select_device`). After a successful first test, the 1.7B-CustomVoice variant can be chosen in
`runtime.tts_model` for a quality comparison. Model, Python and voices are set in `project.yaml`
([Project brief](CONFIGURATION.md#project-brief)); a changed model variant, voice or other input starts a new probe
instead of quietly continuing an old run ([Runs, resume and input binding](BUSINESS_LOGIC.md#runs-resume-and-input-binding)).

Then check the environment:

```powershell
.\.venv\Scripts\pla.exe doctor .\projects\energy-models --json
```

`doctor` shows the packages of the TTS environment, the GPU PyTorch detects and, where present, the HIP version. It
loads no model weights and generates no speech. It also checks the subscription logins, which the audio probe itself
does not need.

## Set up local Qwen on macOS and Linux

Qwen gets its own **Python 3.12 environment** in `.venv-tts` (why: D-114), taken from `--python`, from `python3.12` on
PATH, or from the running Python if it is 3.12. The setup installs pinned package versions, downloads the pinned model
revision and checks a small calculation on the chosen device. It produces no voice sample.

On an Apple Silicon Mac:

```sh
brew install sox
.venv/bin/python scripts/setup-qwen.py --device mps
```

On MPS the worker uses Float32 and no CUDA calls. This path is implemented but still needs a real Qwen listening test on
Apple hardware (see V-20). If there are problems, choose `--device cpu` explicitly; recording on the CPU can take much
longer. For Intel Macs, Gemini is the intended audio path; the Qwen/PyTorch package set pinned here is not validated
for them.

Linux without a GPU:

```sh
sudo apt install sox libsndfile1
.venv/bin/python scripts/setup-qwen.py --device cpu --torch-index-url https://download.pytorch.org/whl/cpu
```

Linux with a suitable NVIDIA GPU and a driver for CUDA 12.8:

```sh
.venv/bin/python scripts/setup-qwen.py --device cuda:0 --torch-index-url https://download.pytorch.org/whl/cu128
```

Linux with an AMD GPU supported by ROCm 6.4:

```sh
.venv/bin/python scripts/setup-qwen.py --device cuda:0 --torch-index-url https://download.pytorch.org/whl/rocm6.4
```

The wheel index must match the hardware and the driver. These examples use PyTorch and torchaudio 2.9.1 according to the
[official version overview](https://pytorch.org/get-started/previous-versions/#v291); the shared Qwen packages are pinned
in `requirements-tts.txt`. Real Qwen listening tests on Linux are still outstanding (see V-21).

`--device auto` (the default) picks CUDA/ROCm, otherwise MPS, otherwise CPU. When an explicitly chosen GPU is missing,
the setup stops; it never quietly switches to the CPU.

The setting is saved locally in `.studio/tts-runtime.json` (installed package versions in
`.studio/tts-requirements-installed.txt`) and used for new Studio projects. For an existing project under `projects/`:

```sh
.venv/bin/python scripts/setup-qwen.py --device mps --project projects/energy-models
.venv/bin/pla doctor projects/energy-models
```

The previous project configuration is saved first (`reports/project-before-qwen.yaml`). A project with a running job
stays locked. Speech generation starts only after your approval in the Studio.

## Voice samples

A voice sample (`audio-probe`) is a technical check of the local Qwen setup, not a reviewed podcast episode. It speaks
the bundled test dialogue, assembles the speaker segments and pauses, normalises the loudness and exports an MP3. Gemini
voices: [Voice library](AUDIO.md#voice-library).

### Make a sample and resume it

With FFmpeg set up ([FFmpeg](#ffmpeg)), in each new PowerShell window:

```powershell
$ffmpegBin = (Resolve-Path .\tools\ffmpeg\bin).Path
$env:PATH = "$ffmpegBin;$env:PATH"
.\.venv\Scripts\pla.exe doctor .\projects\energy-models --json
.\.venv\Scripts\pla.exe audio-probe .\projects\energy-models --approve-audio
.\.venv\Scripts\pla.exe status .\projects\energy-models
```

After an interruption of the same unchanged audio run:

```powershell
.\.venv\Scripts\pla.exe resume .\projects\energy-models
```

`resume` keeps the approval of an unchanged audio probe and reuses finished stages and audio segments
([Human approvals](BUSINESS_LOGIC.md#human-approvals), [Runs, resume and input binding](BUSINESS_LOGIC.md#runs-resume-and-input-binding)).

The command writes:

| File under `probes/audio/<run_id>/` | Content |
| --- | --- |
| `audio.mp3` | Automatically assembled voice sample |
| `chapters.json` | Chapters with measured time positions |
| `timeline.json` | Mapping between script segments and audio times |
| `transcript.md` | Spoken text of the test dialogue |
| `audio_report.json` | Technical audio measurements and target parameters |

The TTS report `runs/<run_id>/tts_report.json` holds the model revision, package versions, GPU data, load time and the
render time of each segment, and shows which segments came from the cache.

Judge pronunciation, naturalness and consistent voices from the MP3; no manual editing is needed. The technical reports
never claim a passed listening review; that stays a human task (other limits: [Out of scope](PRODUCT.md#out-of-scope)).
The measurements of the pilot run of 2026-09-13 (model load time, GPU memory used, synthesis time per segment) are in
the Git history of the removed `docs/windows-pilot.md`.

### Compare German and English

`language` in `project.yaml` chooses both the bundled dialogue and the Qwen language for `audio-probe`: `de-DE` for
German (default), `en-US` for English. Transcript and chapter titles follow it, and it is part of the audio cache key
([Qwen](AUDIO.md#qwen)).

The voices currently chosen for the English variant:

```yaml
language: en-US
voice_profile:
  host_a: Aiden
  host_b: Vivian
```

To hear both, create a second project in the other language with the same voices, model and seed; the topic does not
matter, since the dialogue is bundled. The texts cover the same content; speaking pace and duration can differ by
language.

```powershell
.\.venv\Scripts\pla.exe init .\projects\energy-models-de --topic "Energiebasierte Modelle" --language de-DE
.\.venv\Scripts\pla.exe audio-probe .\projects\energy-models-de --approve-audio
```

A changed language or voice needs a new `audio-probe` run. The language choice affects the voice sample only, not
the Codex connection probe.

### Listen to all nine voices

The installed CustomVoice model provides `Ryan`, `Serena`, `Aiden`, `Vivian`, `Uncle_Fu`, `Ono_Anna`, `Sohee`, `Eric` and
`Dylan` (`VOICES` in `scripts/generate-voice-samples.py`; catalog: [Providers and models](PRODUCT.md#providers-and-models)).
A separate script speaks the same short text in English and German for every voice. It takes the Qwen settings of the
given project and does not change its voice configuration.

With FFmpeg on the current PATH:

```powershell
.\.venv\Scripts\python.exe .\scripts\generate-voice-samples.py --project-dir .\projects\energy-models
```

The results go to `projects/voice-samples/`: a generated listening index with the single files and time marks
(`README.md`), 18 single MP3 files and one continuous comparison file per language, all local and excluded from Git.
The continuous files follow the voice list above; chapter files and transcripts map the sections to the voices.

- `--languages en-US` or `--languages de-DE` limits a new call to one language; `--output-dir` chooses another output
  folder.
- Running it again with the same settings reuses valid Qwen segments from the cache; the assembly runs again.
- To pick a voice, copy its name into `voice_profile.host_a` or `voice_profile.host_b` and start a new probe run. The
  two hosts need different voices.

## Move to another computer

Copy the repository and the folders you want under `projects/`. Do not copy `.venv`, `.venv-tts` or Windows binaries;
set them up again locally. Personal projects are excluded from Git, so a checkout alone does not carry them over.

Finished MP3 files and scripts stay readable. Before a new local recording, configure the project for this computer with
`setup-qwen.py --project …` (Windows: `setup-qwen.ps1 -ProjectDir …`). Old running jobs partly contain absolute paths and
approvals bound to their inputs; resuming them on another computer is not guaranteed. After a configuration change,
approve a new audio run. Adjust locally imported sources ([Local files](SECURITY.md#local-files)) and explicitly set
program paths such as `runtime.codex_executable` where needed.

## Update the Studio

1. Get the new code, for example with `git pull`. The controller is installed in editable mode (`pip install -e .`), so
   the code itself is read from `src/`.
2. If the update changed the dependencies in `pyproject.toml` (the controller needs them current, including
   `pypdf[fonts,crypto]`, which since 2026-11-14 brings `cryptography` for AES-locked PDFs; D-245), reinstall. On Windows, only when no other `pla` process uses `.venv\Scripts\pla.exe`, for example
   a CLI run in another window:

   ```powershell
   .\.venv\Scripts\python.exe -m pip install -e .
   ```

   On macOS and Linux, `sh scripts/setup.sh` does the same. If the update named a newer FFmpeg build, run
   `scripts/setup-ffmpeg.ps1` once more ([FFmpeg](#ffmpeg)); the older build keeps working until then.
3. Restart the Studio: a running server and its scheduler keep the code they started with, and reloading the browser
   page is not enough. When the Studio notices new code it shows "The Studio has new code" („Das Studio hat neuen Code“) with
   **Restart as soon as nothing is running** („Neu starten, sobald nichts läuft“); see
   [Stopping and resuming](STUDIO.md#stopping-and-resuming). Alternatively, once the running job has finished, click
   **Quit Studio** („Studio beenden“) and start it again.
4. Only on a system without a credential store: enter the keys that were kept only in the Studio again; they lived in
   the old server's memory ([Keys in the credential store](SECURITY.md#keys-in-the-credential-store)). Until then,
   queued episodes show the key their route needs, such as "waiting for the Google key" („wartet auf den Google-Key“)
   for Gemini through Google or "waiting for the OpenRouter key" („wartet auf den OpenRouter-Key“) for Gemini through
   OpenRouter.

A failed restart leaves its reason in `.studio/relaunch.log` ([Log files](#log-files)).

## Logs and diagnosis

### Log files

| File | Written by |
| --- | --- |
| `.studio/studio.log` | The Studio server |
| `<project>/studio/worker.log` | Each job process the Studio starts |
| `<project>/logs/pla.log` | Single CLI commands that are given a project folder |
| `.studio/relaunch.log` | A restart of the Studio; holds the reason when the new server fails before its own log starts (why: D-117) |
| `<project>/studio/stderr/<job>.log` | Error output of a job process |
| `runs/<run_id>/failures/<stage>_<attempt>_<time>.txt` | Cleaned traceback of a stage that stopped |
| `<project>/studio/failures/worker_<time>.txt` | Cleaned traceback of a job process that failed unexpectedly |

`.studio/` is in the Studio's workspace, normally the repository folder. `studio.log`, `worker.log` and `pla.log` rotate
at 2 MB (`logs.MAX_BYTES`) and keep three older files (`logs.BACKUPS`). `relaunch.log` starts afresh once it reaches
1 MB. Error-output files of finished jobs older than an hour are removed when the next job process starts.

Log files and terminal output are filtered for credentials, tracebacks included (`logs.scrub`), and so are the
traceback files ([Credentials in traces, diagnostics and logs](SECURITY.md#credentials-in-traces-diagnostics-and-logs)).

### When a step fails

- **Unexpected program error.** The Studio message stays short; the hold card opens the cleaned traceback as text
  under **Technical details** („Technische Details“), and `pla status` lists the same files ("Technical failure
  logs").
- **Stop with a domain reason** (quota, missing evidence, review objections). The log gets one line without traceback
  and the message names no traceback file, but the stop is still recorded under `runs/<run_id>/failures/`, like every
  stage stop (`runner.execute_stages`).
- **Job process ended without a result**, for example after a crash. The Studio sets its run back to resumable and shows
  the last lines of `<project>/studio/stderr/<job>.log`, filtered for credentials, under **Technical details**.
- **Per-call records** (provider choice, diagnostics, failures, rejected output) are in `runs/<run_id>/calls/`
  ([Run folder and manifest](ARCHITECTURE.md#run-folder-and-manifest)).

### Exit codes

Every `pla` command returns `0` for success, `1` for blocked or failed, `2` for a quota pause and `130` for an
interruption. `2` also covers a quota pause raised outside a run (`pla publish-kit`) and a paused series review.
`pla doctor` returns `1` when the installation is not ready; `pla quota` returns `2` when a subscription is
usable but none has quota left, and `1` when none is usable. `--json` gives machine-readable results
([Commands](PRODUCT.md#commands)).

## Project page

The project page `https://thorfinson.github.io/podcast-automate/` plays the two listening samples in the browser, since
a README on GitHub shows no audio player and its link to an MP3 starts a download (why: D-204). Its source is `site/index.html`;
`.github/workflows/pages.yml` publishes it to GitHub Pages on every push to `main` that changes `site/`, `docs/media/`
or the Studio's fonts, and by hand (Actions › Pages › **Run workflow**). The workflow copies next to the page only the
MP3 and PNG files of `docs/media/` and the fonts with their license; nothing else of the repository is published.

- **The samples** are `docs/media/sample-understanding-money-ep01-ch1.mp3` (English, translated from the German
  script and recorded on Eleven v4 Turbo) and `docs/media/sample-geld-verstehen-ep01-ch1.mp3` (German, the published
  recording's first chapter, assembled from the cached passages without the season's music), each 64 kbit/s mono with
  the AI marking in its tags and a transcript beside it. `.gitignore` excludes every other MP3.
- **The social preview** `docs/media/social-preview.png` (1280 × 640) is the page's `og:image`; for the repository
  it is uploaded by hand under Settings › General › Social preview, which has no API.

## Release a version

A release is a pushed version tag `vX.Y.Z`; `.github/workflows/release.yml` builds, checks and tests it and creates
its GitHub release (why: D-158). Releases stay on GitHub, nothing is published to PyPI (why: D-203). Versions are
semantic; the first public release is 0.2.0.

1. Set `version` in `pyproject.toml` to `X.Y.Z` and move the entries under `## [Unreleased]` in `CHANGELOG.md` into
   a new section `## [X.Y.Z] - YYYY-MM-DD`.
2. Merge this to `main` and wait until the checks `lint` and `tests passed` of `.github/workflows/tests.yml` pass with
   the test legs run (a version change touches `pyproject.toml`, so they run). CI tests Linux with Python 3.13 only;
   to see the other systems before tagging, start the release workflow's dry run on `main` (Actions › Release ›
   Run workflow), which builds and tests like a release but checks no tag and creates no release (D-209).
3. Tag that commit and push the tag. Tags `v*` are protected by a repository ruleset: only the repository's
   administrator creates, moves or deletes them.

   ```sh
   git tag vX.Y.Z
   git push origin vX.Y.Z
   ```

The workflow then, each step only after the previous one passed:

- checks that the tagged commit is on `main`, that the tag equals `v` plus the version in `pyproject.toml` and that
  `CHANGELOG.md` has a `## [X.Y.Z]` section with content;
- runs the same lint checks as `lint` in `tests.yml`;
- builds the sdist and the wheel (`python -m build`), checks them with `twine check --strict` and checks that the
  wheel holds every data file of the package (catalogs, prompts, web files). The versions of `build` and `twine` are
  pinned in the `release` extra of `pyproject.toml`; Dependabot proposes updates, and the dry run tries them;
- runs both test suites on Linux, macOS and Windows with Python 3.12 and 3.13 against the installed wheel, the Python
  suite in three shards, two on macOS (`scripts/test_shards.py`); every leg first checks
  `ffmpeg -version && ffprobe -version`, so in CI a missing FFmpeg fails the leg (locally the audio tests still skip);
- creates the GitHub release with the version's CHANGELOG section as its notes and the wheel and the sdist attached;
  a version with `a`, `b`, `rc` or `dev` in it becomes a pre-release.

A release run is never cancelled half-way, so a tag always gets its release. Every action in the workflows is pinned
by commit SHA with its version as a comment, and Dependabot moves both (why: D-244). The attached wheel installs the `pla`
command without a checkout, for example
`pipx install https://github.com/Thorfinson/podcast-automate/releases/download/vX.Y.Z/podcast_automate-X.Y.Z-py3-none-any.whl`;
the launchers and the FFmpeg and Qwen setup scripts come only with a checkout.

**Repository setup**, done on 2026-11-10: the rulesets for `main` and for tags `v*`, and private vulnerability
reporting, the only reporting channel of the [security policy](../SECURITY.md). How changes reach `main` under the ruleset is in
  [CONTRIBUTING](../CONTRIBUTING.md#how-a-change-reaches-main).
