---
title: User guide
doc_type: guide
status: current
last_reviewed: 2026-12-23
---

# User guide

From nothing to your first episode: install, set up access, run a small trial, know what it costs. Everything here is
explained in full elsewhere; the links lead there. Labels are quoted as the English Studio shows them.

You give Podcast Automate a topic. It researches sources, plans a series, has Claude write each episode as a dialogue,
checks the text against the sources and records it with synthetic voices. You decide three times on the way: on the
plan, on each script and on each recording.

## 1. Install

You need Python 3.12 or 3.13, Git and FFmpeg. Get the code with
`git clone https://github.com/Thorfinson/podcast-automate.git`, then run in its folder:

| System | Setup | Start |
| --- | --- | --- |
| Windows 11 | the commands of [Install on Windows 11](OPERATIONS.md#install-on-windows-11), FFmpeg included | double-click `Podcast-Studio.cmd` |
| macOS | `brew install python@3.12 ffmpeg`, then `sh scripts/setup.sh` | double-click `Podcast-Studio.command` |
| Ubuntu | `sudo apt install python3 python3-venv ffmpeg`, then `sh scripts/setup.sh` | `sh Podcast-Studio.sh` |

The Studio opens in your browser at `http://127.0.0.1:8765`. Only this computer can reach it. Keep its window open while
it works.

## 2. Set up access

**For the text you need Claude Code, whatever else you use:** it writes every script. Install it
([Install the CLIs](OPERATIONS.md#install-the-clis)), then choose one of these:

| Your access | What to do | What it covers |
| --- | --- | --- |
| A Claude subscription | `claude auth login` in a terminal | everything |
| An Anthropic API key, no subscription | store it in **Settings** under "Anthropic key", choose a text model "… Anthropic API key" and set a money limit | everything, billed per call |

Optional, for research and reviews beside Claude: a ChatGPT subscription through the Codex CLI (`codex login`), which
takes over when your Claude quota is empty, or an OpenRouter key with a Perplexity key. Neither can write the scripts.

**For the voices** store one key in **Settings** and choose that provider under "Audio":

- **Google key**: Gemini voices, the usual choice;
- **ElevenLabs key**: the voices of your ElevenLabs account;
- **OpenRouter key**: Gemini voices through OpenRouter.

Without a choice the Studio records with local Qwen, which needs a graphics card and
[its own setup](OPERATIONS.md#set-up-local-qwen-on-windows).

Press **Check connections** in **Settings**. It tells you what is missing without calling a model. Keys stay in your
operating system's credential store ([Secrets and keys](SECURITY.md#secrets-and-keys)).

## 3. Make a trial first

A trial runs the whole way once, small: at most three research questions and one episode of about 20 minutes. It
usually takes a few hours.

1. Click **New project** and tick **Trial: a narrow topic, one short episode**.
2. Say in the chat what the episode should explain, for whom and in which language, or send an empty message for a
   sample topic. Take the proposed brief over with **Apply this selection**.
3. Click **Start the research**. If the research plan waits for you, read it and press **Approve plan**.
4. Read the table of contents. Ask for changes, or press **Approve & write the first episode**.
5. Read the script. Leave feedback for a revision, or go on to the audio approval, confirm that you read it and press
   **Generate audio**.
6. Listen, and download the MP3 with its chapters, transcript and show notes.

You can close the browser at any time; the work goes on as long as the Studio runs. When a step stops, the project's
card says why and offers the way on, usually **Resume**. Finished work is kept.

A full series is the same path without the trial tick. Its episodes are written one after another, and you can read
each before the next begins.

## 4. What it costs

- **On a subscription** nothing is billed per call, but a series uses much of your plan's quota. When it is used up, the
  run waits and goes on after the reset.
- **On an API key** every call is billed, and nothing starts without your **Money limit per run in USD**. A trial uses at
  most 45 USD per run (research and script are one run each); a call that is already running may go slightly over. The
  session that writes an episode alone costs about 20 to 25 USD and does not start with less than 16 USD left.
- **A full series** of 14 to 19 episodes was worth 605 to 809 USD at API prices, about 40 to 60 USD per episode.
- **The voices** are billed by their provider. A season of 15 episodes took about 267,000 ElevenLabs credits, about
  94 EUR.

The measurements are in the [README](../README.md#what-it-costs), the rules in
[Money limit](BUSINESS_LOGIC.md#money-limit). The provider's own bill is what counts.

## 5. Before you share an episode

Scripts and voices come from AI models, and the exports say so. Check the facts, the rights of quoted sources and your
platform's rules for AI content ([Source rights and privacy](SECURITY.md#source-rights-and-privacy)).

## When you need more

- Every page and button of the Studio: [STUDIO](STUDIO.md)
- The command line: [Commands](PRODUCT.md#commands)
- A step fails: [When a step fails](OPERATIONS.md#when-a-step-fails) and [GOTCHAS](GOTCHAS.md)
- Update: [Update the Studio](OPERATIONS.md#update-the-studio)
