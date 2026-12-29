"""Local browser workspace. Reuses the production pipelines in isolated workers."""
from __future__ import annotations

import errno
import ipaddress
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import datetime, timezone
from typing import Literal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs, urlsplit, unquote
from urllib.request import urlopen

from pydantic import Field

from .errors import AppError
from . import attachments
from .call_folders import numbered
from .execution import (ExecutionChoice, MAX_ELEVENLABS_RECORDINGS, MAX_PARALLEL, default_jev_probe, jev_probe_enabled,
                        jev_probe_state,
                        selected_execution, set_jev_probe,
                        settings_execution)
from .logs import add_secret, configure_logging, logger, scrub
from .models import (Contract, EpisodeScript, Failure, ResearchLimits, RunManifest, RuntimeSettings, SeriesGoal,
                     TopicBrief, host_labels, now)
from .episode_audio import reading_hash, recording_unmarked, saved_approval, saved_expression
from .expression import BACKCHANNEL, TAG
from .runner import LIMIT_DETAIL_VALUES, manifest_path
from .run_budget import (approve_criterion_gap, approve_model_call_limit, approve_research_gap, approve_research_plan,
                         approve_fresh_attempts, approve_research_retry, approve_residual_finish, approve_text_switch,
                         decide_review_disagreement, fresh_attempts_available, switch_choice,
                         text_switch)
from .subscriptions import parse_iso
from .script_artifacts import SPOKEN_WORDS_PER_MINUTE, run_rate
from .scripting import (REVISION_MINUTES, next_episode, outline_episodes as outline_rows, outline_hash,
                        outline_series_review, script_metrics, style_notes)
from .series_chain import leave_runs, series_state
from .elevenlabs_speech import account_voices
from .speech_takes import recording_view
from .speech import (ELEVENLABS_PROVIDER, OWN_AUDIO, AudioChoice, GEMINI_VOICES, PASSAGE_PROVIDERS, QWEN_VOICES, REMOTE_PROVIDERS,
                     audio_catalog, audio_generation_record, own_audio, selected_audio, same_audio_generation)
from .music import music_hash, music_record, stored_music
from .storage import (approval_hash, approves_brief, atomic_text, digest, file_hash, file_lock, init_project, inside,
                      load_project, project_hash, project_lock, read_text, read_yaml, write_json, write_yaml)
from .publish_kit import PODCAST_FILES, PODCAST_FOLDER, saved_kit, saved_podcast_kit
from .voice_samples import (SAMPLE_TEXTS, generate_pair, pair_view, ready_pair_file, ready_sample, sample_inventory,
                            sample_path)
from .spoken_forms import (SpokenForms, fitting_overrides, load_forms, report as pronunciation_report, spoken_text,
                           with_override)
from .studio_progress import memo
from .studio_messages import clean, language_of, paths_only, user_text
from . import project_versions, provided_works, research_extension, studio_allowances, studio_settings, studio_text, subscriptions
from .studio_text import Localized, t
from . import key_store
from .key_store import Vault
from .sources import core_usage
from .production_report import production_report
from .studio_scripts import review_notes, script_previews
from .downloads import disposition, download_names, name_part, podcast_download, podcast_zip
from .trial import trial_brief, trial_facts
from .studio_trash import has_artifacts, move_contents
from .platforms import configure_path, venv_python
from .process import stop_process_tree
from .cost_estimate import COST_TABLE_MEASURED_ON, DEFAULT_USD_PER_CALL
from .text_settings import (BILLED_TEXT_PROVIDERS, CLAUDE_EFFORTS, CLAUDE_MODELS, CODEX_MODELS, DEFAULT_CLAUDE_EFFORT,
                            DEFAULT_CLAUDE_MODEL,
                            DEFAULT_CODEX_MODEL, DEFAULT_REASONING_EFFORT, EFFORT_EQUIVALENTS, OPENROUTER_EFFORTS,
                            OPENROUTER_MODELS, REASONING_EFFORTS, TEXT_PRESETS, TEXT_PROVIDERS,
                            auto_candidates, provider_model, text_preset, validate_model, validate_reasoning)

VOICES = QWEN_VOICES
# A job paused by a subscription limit is resumed automatically at its named reset, at most this often.
MAX_AUTO_RESUMES = 3
SCHEDULER_INTERVAL_SECONDS = 30
# Each project runs one main job (text work, or local Qwen audio); this many projects work at once.
# Local Qwen needs the graphics card, so only one project renders with it at a time.
MAX_PROJECT_JOBS = 3
# A paused text job in one of these states stays the project's job even when a later audio job exists.
ATTENTION = {"blocked", "failed", "interrupted", "waiting_for_quota", "pending", "review_ready"}
# Empty credit and an expired login do not come back by waiting, so the scheduler never resumes them; neither does a
# refused Anthropic key or account without credit (D-145). An expired subscription login is resumed only once a login
# check passes (Studio.resume_after_login, D-155); the login itself stays the user's.
NO_AUTO_RESUME = {"openrouter_credits", "authentication_required", "anthropic_credits", "anthropic_authentication",
                  "perplexity_credits", "perplexity_authentication"}
# Technical stops of a research or script run that a later attempt usually passes: a call that ran out of time or
# went silent, a failed provider turn, a connection that dropped, a research call without an observable web search
# (repeated once in the call first, provider_pool.REPEATED_ONCE), an answer without a readable result. The scheduler
# resumes them by itself, MAX_AUTO_RESUMES times without progress after these pauses (2026-10-02: about 186 resumes by
# hand against 8 automatic ones, which covered quota waits only; D-155 added the last two). Editorial decisions,
# limits, credit and logins are never among them, and neither is a correction loop that spent its attempts on answers
# it rejected (run_budget.REASKED_MARKER), which the fresh-attempt pre-approval covers instead.
TRANSIENT_STOPS = {"timeout", "stall", "claude_failed", "codex_failed", "claude_structured_output",
                   "openrouter_connection", "openrouter_unavailable", "perplexity_failed", "search_not_observed",
                   "invalid_model_output"}
TRANSIENT_BACKOFF_MINUTES = (10, 30, 90)
# Stops a fix of the code usually clears: a saved state the code then reads again, an unexpected program error. Each
# gets one automatic resume once the Studio's code changed after the stop (D-155: all five such stops of the Sep/Oct
# series cleared exactly so, 1 to 62 minutes after the fix); a stop after that resume waits for the next update.
CODE_UPDATE_STOPS = {"invalid_research_checkpoint", "processing_failed"}
# How often the scheduler checks the login of a run stopped for an expired one (resume_after_login), and when it last
# did per (project root, run id). Kept by this server process only: a restarted Studio checks again at once.
LOGIN_CHECK_SECONDS = 300
LOGIN_CHECKS: dict[tuple[str, str], float] = {}
# Each lane keeps its own parked job (park); paused_job.json is the single slot of Studios before 2026-10-02.
LANES = ("research", "script", "audio")
# Jobs that never write exports: while one of them holds the project lock, downloads read without it.
TEXT_ACTIONS = {"assistant", "research", "plan", "replan", "script", "episode", "episodes", "revise", "series_review", "check",
                "audio_sample", "audio_samples"}
# The jobs of the script lane: the outline, its approval with the first episode, the next or every remaining episode
# in order (D-184), a revision and the series review over the published episodes.
SCRIPT_ACTIONS = {"plan", "replan", "script", "episode", "episodes", "revise", "series_review"}
# Names start with a word character, so no segment can be "..".
DIAGNOSTIC_FILES = re.compile(r"(runs/\w[\w.-]*/(?:\w[\w.-]*/)*\w[\w.-]*\.(?:txt|md|json)|studio/failures/\w[\w.-]*\.txt"
                              r"|studio/stderr/[a-f0-9]{32}\.log)")
CHAT_LIMIT_STEP = 50
# Refusals of a start that only mean "not now": a waiting row keeps its approval and is tried again on a later pass.
NOT_NOW = {"audio_capacity", "project_busy", "studio_capacity", "episode_busy", "gpu_busy", "studio_restarting",
           "studio_stopping"}
# What one project's files or state can raise in a scheduler step.
PROJECT_TROUBLE = (AppError, OSError, ValueError, KeyError, TypeError, AttributeError)
# A download nobody reads any more ends after this long, so it does not hold its recording or its ZIP for ever.
STALLED_DOWNLOAD_SECONDS = 600
# How long a starting server waits for its port (bound_server).
PORT_WAIT_SECONDS = 5


@contextmanager
def own_trouble(project, step):
    """One project's trouble costs a scheduler step only that project: it is logged, and the others go on. Review
    2026-12-23: a queued episode whose folder had gone to the archive raised FileNotFoundError on every pass, and no
    recording of any later project started any more."""
    try:
        yield
    except PROJECT_TROUBLE as exc:
        logger("studio").warning("%s: %s übersprungen (%s).", step, project, type(exc).__name__, exc_info=exc)


def refuse_row(rows, matches, exc):
    """Keep in a waiting row why it did not start; it no longer waits, and the page shows the reason."""
    for row in rows:
        if matches(row):
            if isinstance(exc, AppError):
                stored_message(row, exc.args[0] if exc.args else str(exc), "error")
                row["error_code"] = exc.code
            else:
                stored_message(row, t("server.request.failed"), "error")
                row["error_code"] = "processing_failed"


# What a project card needs of a research question: its state and what the resume and stop decisions count
# (app.js blockedSettled, unadvised, canResume). Findings, sources and review notes made the list 2 MB, read
# again on every poll (2026-10-01); the project page still gets the whole rows.
OVERVIEW_QUESTION_FIELDS = ("id", "question", "kind", "status", "outcome", "depends_on", "accepted_gap", "reopened",
                            "reopenable", "retries", "auto_retries", "retry_requested", "access_gap_requested",
                            "activity", "steps", "web_attempts")


def overview_job(job):
    """The job as a project card sees it: the research ledger with short question rows. A row's advice keeps what the
    card's one-click step needs (the decision card's adoption: the hint a retry carries, the limit a raise names)."""
    ledger = ((job or {}).get("progress") or {}).get("research_questions")
    if not isinstance(ledger, dict) or not ledger.get("questions"):
        return job
    rows = [{**{field: row[field] for field in OVERVIEW_QUESTION_FIELDS if field in row},
             **({"advice": {key: row["advice"][key] for key in ("key", "recommendation", "hint", "limit") if key in row["advice"]}}
                if isinstance(row.get("advice"), dict) else {})} for row in ledger["questions"]]
    return {**job, "progress": {**job["progress"], "research_questions": {**ledger, "questions": rows}}}

# The parts of a project page that change only with its content: the page polls without them (Studio.status) and loads
# them again when content_version changes (D-159; 2026-10-07: each 2.5 s poll carried 2.5-3.7 MB).
HEAVY_FIELDS = ("research", "outline", "episodes", "script_previews")


def slim_job(job):
    """A job without its stages' output hashes, which the page never reads (about 5.6 of an audio job's 6.7 KB)."""
    run = (job or {}).get("run")
    if not isinstance(run, dict) or not isinstance(run.get("stages"), dict):
        return job
    stages = {name: {key: value for key, value in stage.items() if key != "outputs"} if isinstance(stage, dict) else stage
              for name, stage in run["stages"].items()}
    return {**job, "run": {**run, "stages": stages}}


def content_version(data):
    """A fingerprint of a project page's heavy parts; the route computes it outside the Studio's mutex."""
    return digest({key: data.get(key) for key in HEAVY_FIELDS})


def status_view(data):
    """The project page without its heavy parts and with slim jobs: what the page polls (Studio.status)."""
    view = {key: value for key, value in data.items() if key not in HEAVY_FIELDS}
    for key in ("job", "main_job"):
        view[key] = slim_job(view.get(key))
    view["audio_jobs"] = [slim_job(job) for job in view.get("audio_jobs") or []]
    view["parked_jobs"] = [slim_job(job) for job in view.get("parked_jobs") or []]
    if isinstance(view.get("run"), dict):
        view["run"] = slim_job({"run": view["run"]})["run"]
    return view


def project_music(root):
    """The project's music as the page shows it, and the record a recording binds: (None, None) without music, a view
    with ``error`` when studio/music.json or its file no longer holds (music.music_choice)."""
    try:
        record = music_record(root)
    except AppError as exc:
        return {"error": exc.args[0] if exc.args else exc.code, "code": exc.code}, None
    if record is None:
        return None, None
    return {key: record[key] for key in ("title", "author", "source", "license")}, record


def stale_reasons(report, script_hash, voices, stored, current, music=None, unmarked=False):
    """Why a recording no longer matches its episode, as the page names it: "script", "voices", "music" (D-189),
    "ai_marking" for an MP3 without the AI marking (D-154), or each field of the audio choice that differs (expression
    aside, as in same_audio_generation)."""
    reasons = []
    if report.get("script_sha256") != script_hash:
        reasons.append("script")
    if report.get("voices") != voices:
        reasons.append("voices")
    if report.get("music") != music:
        reasons.append("music")
    if unmarked:
        reasons.append("ai_marking")
    try:
        first, second = (AudioChoice.model_validate(value).model_dump() for value in (stored, current))
    except (ValueError, TypeError):
        return reasons or ["audio"]
    for key in sorted((set(first) | set(second)) - {"expression"}):
        if first.get(key) != second.get(key) and key not in reasons:
            reasons.append(key)
    return reasons



def stop_code(job):
    """The code and stage of a stopped job: the worker's own error first, it is newer than stage records."""
    stages = ((job or {}).get("run") or {}).get("stages") or {}
    stage, error = next(((name, record["error"]) for name, record in stages.items()
                         if isinstance(record, dict) and record.get("error")), (None, None))
    if (job or {}).get("error_code"):
        return job["error_code"], None
    return (error or {}).get("code"), stage


def lane(job):
    """The work a job belongs to; a new job of the same lane replaces a paused one, another lane parks it."""
    action = (job or {}).get("action")
    kind = ((job or {}).get("run") or {}).get("kind")
    if action == "research" or kind == "research":
        return "research"
    if action in SCRIPT_ACTIONS or kind in {"script", "series_review"}:
        return "script"
    if action == "audio" or kind == "episode_audio":
        return "audio"
    return None


def parked_paths(root):
    """The project's parked job files: one per lane, then the single slot older Studios wrote."""
    return [root / "studio" / f"paused_{name}.json" for name in LANES] + [root / "studio/paused_job.json"]


def park(root, new_job):
    """Keep a paused text or audio job visible while a job of another lane uses studio/job.json. Each lane parks in
    its own file, so a chat, a check, a voice sample or a run of another lane never displaces a parked run (2026-10-02:
    a chat parked over a stopped research run, whose stop card and scheduled resume then disappeared)."""
    current = read_json(root / "studio/job.json", {}) or {}
    resumed_run = (new_job.get("run") or {}).get("run_id") if new_job.get("action") == "resume" else None
    for parked in parked_paths(root):
        if not parked.exists():
            continue
        # A resume of the parked run continues it; a new job of the same lane supersedes it.
        old = read_json(parked, {}) or {}
        resumed = resumed_run is not None and resumed_run == (old.get("run") or {}).get("run_id")
        if resumed or (new_job.get("action") != "resume" and lane(new_job) is not None and lane(old) == lane(new_job)):
            parked.unlink()
    if (current.get("run") and current.get("status") in ATTENTION and lane(current)
            and lane(current) != lane(new_job) and not (resumed_run is not None
                and resumed_run == current["run"].get("run_id"))):
        write_json(root / "studio" / f"paused_{lane(current)}.json", current)


def chat_limits(root, limits):
    """The editorial conversation's call allowance: the project's research limit or a raise approved in the Studio."""
    approved = read_json(root / "studio/assistant/limit.json", {}) or {}
    calls = approved.get("model_calls")
    if type(calls) is int and calls > limits.model_calls:
        return limits.model_copy(update={"model_calls": calls})
    return limits


def worker_stderr(root, job):
    """The tail of a worker's error output, when it wrote any."""
    job_id = (job or {}).get("id")
    if not isinstance(job_id, str) or not re.fullmatch(r"[a-f0-9]{32}", job_id):
        return None
    path = root / "studio/stderr" / (job_id + ".log")
    try:
        if not path.is_file() or not path.stat().st_size:
            return None
        lines = [line for line in path.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]
    except OSError:
        return None
    return scrub("\n".join(lines[-12:])[-1500:]) or None


def worker_record(root, job_id):
    return root / "studio/workers" / (job_id + ".json")


def record_worker(root, job_id, process):
    """Note a started worker's pid and creation time beside the job: a later Studio, after a restart, still knows
    whether that worker runs and may stop it. The worker never writes this file, so no write of its job file races."""
    if type(getattr(process, "pid", None)) is not int:
        return
    try:
        import psutil
        started = psutil.Process(process.pid).create_time()
        write_json(worker_record(root, job_id), {"pid": process.pid, "process_started_at": started})
    except Exception:  # Optional: without the record a busy lock still tells a live worker (Studio.vanished).
        logger("studio").warning("Arbeitsprozess %s nicht vermerkt.", job_id, exc_info=True)


def worker_identity(root, job):
    """The pid and start time of a job's worker: the record the Studio writes when it starts one
    (``process_started_at``, psutil creation time in seconds since the epoch), or the fields the worker writes into its
    job file at start, ``pid`` and ``started_process_at`` (that creation time as ISO text, studio_worker.
    process_started_at; until 2026-11-14 skipped here, review leftover). None when neither is there."""
    job_id = (job or {}).get("id")
    record = read_json(worker_record(root, job_id), {}) if isinstance(job_id, str) and re.fullmatch(r"[a-f0-9]{32}", job_id) else {}
    for source in (record or {}, job or {}):
        pid = source.get("pid")
        started = source.get("started_process_at", source.get("process_started_at"))
        if isinstance(started, str):
            moment = parse_iso(started)
            started = moment.timestamp() if moment is not None else None
        if type(pid) is int and pid > 0 and isinstance(started, (int, float)) and not isinstance(started, bool):
            return {"pid": pid, "started": float(started)}
    return None


def process_alive(identity):
    """True while the recorded worker runs, False once it ended or its pid belongs to a later process, None when
    there is no record to tell. The start time may be the creation time or one the worker took itself, a little
    later; a reused pid starts after the recorded worker ended."""
    if identity is None:
        return None
    import psutil
    try:
        process = psutil.Process(identity["pid"])
        created = process.create_time()
        if not (created <= identity["started"] + 2 and identity["started"] - created <= 120):
            return False
        return process.status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False
    except (psutil.Error, OSError):
        return None


class ExternalWorker:
    """A worker an earlier Studio started, verified by pid and start time: enough of Popen for stop_process_tree."""

    def __init__(self, pid):
        import psutil
        self.pid, self._process = pid, psutil.Process(pid)

    def poll(self):
        import psutil
        try:
            return None if self._process.is_running() and self._process.status() != psutil.STATUS_ZOMBIE else 0
        except psutil.Error:
            return 0

    def wait(self, timeout=None):
        import psutil
        try:
            self._process.wait(timeout)
        except psutil.NoSuchProcess:
            pass


def stop_message(job):
    """The message of a stopped job's stop: its stage's error, or the job's own for a stop the worker raised."""
    code, stage = stop_code(job)
    record = (((job or {}).get("run") or {}).get("stages") or {}).get(stage) if stage else None
    error = record.get("error") if isinstance(record, dict) else None
    return str((error or {}).get("message") or (job or {}).get("message") or "")


def login_providers(root, run_id):
    """The subscriptions whose login lets this stopped run go on: its fixed one, either candidate under the automatic
    rule, and both for an OpenRouter run, whose searches run on the subscriptions. A run from before the saved choice
    works with Codex (switch_choice); a run on a key needs no subscription login."""
    from .run_budget import run_text_generation
    selection = run_text_generation(manifest_path(root, run_id).parent) or {}
    provider = selection.get("provider") or "codex_cli"
    if provider == "auto":
        return [name for name in ("claude_code", "codex_cli") if name in (selection.get("candidates") or {})]
    if provider == "openrouter":
        return ["claude_code", "codex_cli"]
    return [provider] if provider in {"claude_code", "codex_cli"} else []


def spent_corrections(job):
    """Whether the stop ends a correction loop that spent its attempts on answers it rejected (run_budget.REASKED_MARKER):
    a model answer that keeps breaking its contract, not a transient failure; the fresh-attempt pre-approval covers it."""
    from .run_budget import REASKED_MARKER
    return REASKED_MARKER in stop_message(job)


def auto_resume(job):
    """When the scheduler resumes this stopped main job by itself: ``(kind, ISO time)``, ``(kind, None)`` once its
    automatic resumes are used up, or None when it never does. ``quota`` waits for the named reset; ``transient``
    waits TRANSIENT_BACKOFF_MINUTES after the stop; ``code_update`` resumes a stop of CODE_UPDATE_STOPS once, as soon as
    the Studio's code changed after it (code_updated_at). The count is of automatic resumes without progress: the
    worker sets it back once a resumed job answered a call (studio_worker.main)."""
    run = (job or {}).get("run") or {}
    code = stop_code(job)[0]
    if not run.get("run_id") or code in NO_AUTO_RESUME:
        return None
    count = job.get("auto_resume_count", 0)
    count = count if type(count) is int and count >= 0 else 0
    if job.get("status") == "waiting_for_quota" and job.get("retry_at"):
        return "quota", job["retry_at"] if count < MAX_AUTO_RESUMES else None
    stopped_run = job.get("status") in {"failed", "blocked"} and run.get("kind") in {"research", "script"}
    if stopped_run and code in TRANSIENT_STOPS and not spent_corrections(job):
        stopped = parse_iso(job.get("finished_at"))
        if stopped is None:
            return None
        if count >= MAX_AUTO_RESUMES:
            return "transient", None
        return "transient", datetime.fromtimestamp(stopped.timestamp() + 60 * TRANSIENT_BACKOFF_MINUTES[count],
                                                   timezone.utc).isoformat()
    if stopped_run and code in CODE_UPDATE_STOPS:
        stopped, updated = parse_iso(job.get("finished_at")), parse_iso(code_updated_at())
        if stopped is None or updated is None or updated <= stopped:
            return None
        return "code_update", updated.isoformat() if count < MAX_AUTO_RESUMES else None
    return None


def waits_for_resume(job):
    """Whether the scheduler resumes this stopped main job by itself at some point: a quota reset, a transient stop's
    pause, a code update (auto_resume with a time), or an expired login it checks (resume_after_login), each while
    automatic resumes are left."""
    if not isinstance(job, dict):
        return False
    plan = auto_resume(job)
    if plan and plan[1]:
        return True
    run = job.get("run") or {}
    count = job.get("auto_resume_count", 0)
    count = count if type(count) is int and count >= 0 else 0
    return (job.get("status") in {"blocked", "failed"} and stop_code(job)[0] == "authentication_required"
            and run.get("kind") in {"research", "script"} and isinstance(run.get("run_id"), str)
            and count < MAX_AUTO_RESUMES)


def latest_provider_choice(work):
    """The decision of the newest model call, with the switch receipt when that call changed provider."""
    calls = numbered((work / "calls").glob("call_*/provider_choice.json"))
    if not calls:
        return None
    choice = read_json(calls[-1], {})
    if not isinstance(choice, dict) or not choice:
        return None
    switch = read_json(calls[-1].with_name("provider_switch.json"))
    keys = ("provider", "model", "reasoning_effort", "mode", "reason", "decided_at", "search")
    return {"call": calls[-1].parent.name, **{key: choice.get(key) for key in keys},
            "snapshots": choice.get("snapshots") if isinstance(choice.get("snapshots"), dict) else {},
            "switch": {key: switch.get(key) for key in ("from", "to", "error_code", "switched_at")}
            if isinstance(switch, dict) and switch else None}


def audio_job_path(root, job_id):
    if not isinstance(job_id, str) or not re.fullmatch(r"[a-f0-9]{32}", job_id):
        raise AppError(t("server.invalid_job"), code="invalid_job")
    return root / "studio/audio_jobs" / (job_id + ".json")


def stored_message(record, message, field="message"):
    """Set a job's message (or a queue row's error). One the Studio wrote itself keeps its catalog key and parameters,
    so every reader sees it in their own language (own_message, D-152); a pipeline message has none."""
    record[field] = str(message)
    if isinstance(message, Localized):
        record.update({f"{field}_key": message.key, f"{field}_params": message.params})
    else:
        record.pop(f"{field}_key", None)
        record.pop(f"{field}_params", None)
    return record


def own_message(record, field="message"):
    """The Studio's own message in the current request's language, or None for a pipeline message. Only while the
    saved text is still what its key wrote: a later writer may have replaced the message and left the key."""
    key, params = record.get(f"{field}_key"), record.get(f"{field}_params") or {}
    if not isinstance(key, str) or not key.startswith("server.") or not isinstance(params, dict):
        return None
    if record.get(field) not in {studio_text.text(language, key, **params) for language in studio_text.LANGUAGES}:
        return None
    return t(key, **params)


def message_language(message):
    """"de" or "en": exact for the Studio's own text (Localized), detected for a pipeline message (D-152)."""
    return message.language if isinstance(message, Localized) else language_of(message)


def reached_limit(job, code):
    """Which run limit a budget stop reached, "model_calls" or "search_rounds", as the stage's failure details keep it
    (runner.failure_details); None for an older run, whose page falls back to reading the message (D-152)."""
    for record in ((job.get("run") or {}).get("stages") or {}).values():
        error = record.get("error") if isinstance(record, dict) else None
        if isinstance(error, dict) and error.get("code") == code:
            limit = (error.get("details") or {}).get("limit")
            if limit in LIMIT_DETAIL_VALUES:
                return limit
    return None


def interrupted_run(path):
    """A run whose worker is gone: the stage it was in is open again."""
    manifest = RunManifest.model_validate(read_yaml(path))
    if manifest.status == "running":
        manifest.status = "pending"
        for stage in manifest.stages.values():
            if stage.status == "running":
                stage.status = "pending"
                stage.error = Failure(code="interrupted", message="Angehalten. Gespeicherten Stand fortsetzen.")
        manifest.updated_at = now()
        write_yaml(path, manifest.model_dump(mode="json"))
    return manifest


def record_interruption(root, *, expected_job_id=None, audio_job_id=None, message=None, shared=None, crash_detail=None):
    """Persist an interruption after the owned worker and its children have exited."""
    with project_lock(root, shared=bool(audio_job_id) if shared is None else shared):
        job_path = audio_job_path(root, audio_job_id) if audio_job_id else root / "studio/job.json"
        job = read_json(job_path)
        if expected_job_id is not None and job.get("id") != expected_job_id:
            raise AppError(t("server.job.changed"), code="job_changed")
        if job.get("status") not in {"running", "interrupted"}:
            return job  # A worker may have saved its final result just before exiting.
        run = job.get("run")
        if run:
            path = manifest_path(root, run["run_id"])
            if path.is_file():
                job["run"] = interrupted_run(path).model_dump(mode="json")
        if not audio_job_id and writes_series(job):
            # The runs the series had begun ahead stopped with it (series_chain, D-293).
            for ahead in [manifest_path(root, run_id) for run_id in leave_runs(root)]:
                if ahead.is_file():
                    interrupted_run(ahead)
        job.update(status="interrupted", finished_at=now())
        stored_message(job, t("server.job.stopped") if message is None else message)
        if crash_detail:
            job["crash_detail"] = crash_detail
        from .studio_progress import safe_script_progress
        progress = safe_script_progress(root, job.get("run"))
        if progress:
            job["progress"] = progress
        write_json(job_path, job)
        return job


def read_json(path, default=None):
    # Through storage.read_text: the server and the workers read files another process is replacing, which on
    # Windows is a sharing violation for a few milliseconds (2026-10-01: Asimov's worker died reading progress.json).
    return json.loads(read_text(path)) if path.exists() else default


def code_updated_at():
    """When the package's code or prompts last changed: a run that stopped earlier on a checkpoint that no longer
    fitted may fit the corrected code (2026-10-01: Asimov's morris_evaluate, fixed after its stop)."""
    package = Path(__file__).parent
    times = [path.stat().st_mtime for path in [*package.glob("*.py"), *package.glob("prompts/*.txt")] if path.exists()]
    return datetime.fromtimestamp(max(times), timezone.utc).isoformat() if times else None


def code_fingerprint():
    """Names, sizes and times of the package's code and prompts. The page is served fresh per request, but the
    server and its scheduler keep the code they started with; a changed fingerprint means an update waits for a
    restart (2026-09-29: five restarts by hand in one day, twice with a running server on old code)."""
    package = Path(__file__).parent
    rows = []
    for path in sorted([*package.glob("*.py"), *package.glob("prompts/*.txt")]):
        try:
            stat = path.stat()
        except OSError:
            continue
        rows.append([path.relative_to(package).as_posix(), stat.st_size, stat.st_mtime_ns])
    return digest(rows)


def relaunch(workspace, port, lan):
    """Start the Studio again in the background, on the same workspace and port, without opening a browser."""
    command = [sys.executable, "-m", "podcast_automate", "studio", str(Path(workspace).resolve()), "--port", str(port),
               "--no-browser", *(["--lan"] if lan else [])]
    options = ({"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
               else {"start_new_session": True})
    # A new server that fails before its own log starts leaves its reason here (2026-10-02: a failed relaunch left
    # no trace at all).
    log = Path(workspace) / ".studio/relaunch.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab" if not log.is_file() or log.stat().st_size < 1_000_000 else "wb") as errors:
        errors.write(f"--- {now()} Neustart: {' '.join(command[1:])}\n".encode("utf-8"))
        errors.flush()
        subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors,
                         close_fds=True, cwd=str(workspace), **options)


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", value):
        raise AppError(t("server.invalid_project"), code="invalid_project")
    return value


class BriefProposal(Contract):
    message: str = Field(min_length=1, max_length=12000)
    topic: str = Field(min_length=1, max_length=500)
    central_question: str = Field(min_length=1, max_length=2000)
    prior_knowledge: str = Field(max_length=3000)
    depth_request: str = Field(min_length=1, max_length=6000)
    # With the central question no more than one discovery takes (research_models.MAX_SEARCH_QUESTIONS).
    focus_questions: list[str] = Field(max_length=31)
    excluded_topics: list[str] = Field(max_length=20)
    language: Literal["de-DE", "en-US"] | None = None
    target_total_minutes: int | None = Field(default=None, ge=1, le=10000)
    seed_urls: list[str] | None = Field(default=None, max_length=50)
    text: TextChoice | None = None
    audio_settings: AudioChoice | None = None
    execution: ExecutionChoice | None = None
    # None keeps the saved value. recency_months=0 removes a saved rule.
    series_goal: SeriesGoal | None = None
    recency_months: int | None = Field(default=None, ge=0, le=120)
    suggested_replies: list[str] = Field(default_factory=list, max_length=4)
    setup_complete: bool = False


class TextChoice(Contract):
    provider: str = "codex_cli"
    model: str | None = Field(default=None, max_length=200)
    max_output_tokens: int = Field(default=32768, ge=1024, le=200000)
    reasoning_effort: str | None = None

    def kwargs(self):
        if self.provider not in TEXT_PROVIDERS:
            raise AppError(t("server.text.choose_provider"), code="invalid_backend")
        defaults = {"codex_cli": (DEFAULT_CODEX_MODEL, DEFAULT_REASONING_EFFORT),
                    "claude_code": (DEFAULT_CLAUDE_MODEL, DEFAULT_CLAUDE_EFFORT)}
        default_model, default_effort = defaults.get(self.provider, (None, None))
        model = provider_model(self.provider, self.model) or default_model
        effort = self.reasoning_effort or default_effort
        validate_model(model)
        validate_reasoning(effort, provider=self.provider, model=model)
        return {"backend": self.provider, "model": model, "reasoning_effort": effort,
                "max_output_tokens": self.max_output_tokens if self.provider == "openrouter" else None}

    def normalized(self):
        selected = self.kwargs()
        return {**self.model_dump(), "model": selected["model"], "reasoning_effort": selected["reasoning_effort"]}


BriefProposal.model_rebuild()


def read_queue(root):
    """Approved Gemini recordings of a project waiting for a free place (Studio.enqueue_audio), in approval order."""
    rows = read_json(root / "studio/audio_queue.json", [])
    return rows if isinstance(rows, list) else []


def write_queue(root, rows):
    write_json(root / "studio/audio_queue.json", rows)


QUEUE_HOLD = "studio/audio_queue_hold.json"


def queue_held(root):
    """Whether the project's recording queue is held (D-195): its rows keep their approvals, the scheduler starts none
    of them, and a new approval joins them instead of starting."""
    return (root / QUEUE_HOLD).is_file()


def queue_view(rows, key_available=True, key="openrouter", held=False):
    """The queue as the audio page shows it. A recording waits for a place, or for the key its route needs (``key``:
    "openrouter" or "google"), which lives only in the server's memory and is gone after a restart (2026-10-02: the
    queue still said it waited for a place), or for the held queue to go on (``held``, D-195)."""
    return [{"episode": row.get("episode"), "position": number, "queued_at": row.get("queued_at"),
             **(queue_error(row) if row.get("error") else {"waiting": "held"} if held else
                {"waiting": "place"} if key_available else {"waiting": "key", "key": key})}
            for number, row in enumerate(rows, 1)]


def queue_error(row):
    """Why a queued recording did not start, in the reader's language where the Studio wrote it (D-152)."""
    error = own_message(row, "error") or row["error"]
    return {"error": str(error), "error_code": row.get("error_code"), "error_language": message_language(error)}


# „Nach dieser Folge anhalten“ (D-207): the running job that writes the remaining episodes ends after the one it writes.
STOP_AFTER = Path("studio") / "stop_after_episode.json"


def writes_series(job):
    """Whether ``job`` writes the outline's remaining episodes one after another: „Alle restlichen“ (``episodes``), or
    the resume of one of its episode runs, which goes on with the series (``series``)."""
    return bool(job) and (job.get("action") == "episodes" or (job.get("action") == "resume" and job.get("series") is True))


def job_outline(root, job):
    """The outline whose remaining episodes ``job`` writes: the one the job names (Studio.start), else, for a job
    started before jobs named it, the project's current outline; None for a job that writes no series."""
    if not writes_series(job):
        return None
    if isinstance(job.get("outline"), str) and job["outline"]:
        return job["outline"]
    work = Studio.outline_work(root)
    return work.name if work is not None else None


def stop_wish(root):
    """The wish on record (stop_after_episode.json), or None. It names the series it ends by its outline (``outline``),
    the episode run it was asked during (``run_id``) and the job asked (``job_id``); a wish written before 2026-11-14
    names only the job."""
    wish = read_json(root / STOP_AFTER, {}) or {}
    return wish if isinstance(wish, dict) and wish else None


def stop_after_asked(root, job=None, outline=None):
    """Whether the job that writes ``outline``'s remaining episodes, or the project's ``job`` (job.json by default), was
    asked to end after its current episode. The wish names the series, so it outlives the job asked: a chat, a check
    or a run of another lane may come between, and the series' resume, by hand or by the scheduler, takes it on."""
    wish = stop_wish(root)
    if wish is None:
        return False
    job = job if job is not None else read_json(root / "studio/job.json", {}) or {}
    if wish.get("outline"):
        target = outline or job_outline(root, job)
        return bool(target) and wish["outline"] == target
    return bool(job.get("id")) and wish.get("job_id") == job.get("id")


def carry_stop_after(root, previous, job, payload):
    """„Nach dieser Folge anhalten“ (D-207) when a new main job starts. The resume of the series the wish names, the
    scheduler's after a quota wait among them, takes it on under its own id (Codex review on #25). A new job of the
    script lane supersedes the series' stopped run and ends the wish. Any other job leaves it: review 2026-11-14, the
    check a stop card offered after an expired login removed it, and the automatic resume wrote every remaining
    episode. ``previous`` is the job.json the new job replaces."""
    wish = stop_wish(root)
    if wish is None:
        return
    outline = wish.get("outline")
    if not outline and previous and wish.get("job_id") == previous.get("id"):
        # A wish from before it named its series names the job asked, whose outline it is.
        outline = job_outline(root, previous)
    continues = job.get("action") == "resume" and bool(payload.get("series"))
    if continues and (payload["series"] == outline if outline else (
            bool(previous.get("id")) and wish.get("job_id") == previous.get("id")
            and (previous.get("run") or {}).get("run_id") == payload.get("run_id"))):
        write_json(root / STOP_AFTER, {**wish, "outline": outline or payload["series"], "job_id": job["id"]})
    elif continues or lane(job) == "script" or (not outline and wish.get("job_id") != (previous or {}).get("id")):
        # Superseded, or a wish from before that no job can match any more (it names a job that is gone).
        (root / STOP_AFTER).unlink(missing_ok=True)
    elif outline and not wish.get("outline"):
        # Pinned to its series now, before the job it names leaves job.json.
        write_json(root / STOP_AFTER, {**wish, "outline": outline})


def read_revisions(root):
    """Revisions asked for while their project was working (Studio.enqueue_revision, D-191), and the outline's
    remaining episodes asked for so (D-192), in the order asked."""
    rows = read_json(root / "studio/revision_queue.json", [])
    return rows if isinstance(rows, list) else []


def write_revisions(root, rows):
    write_json(root / "studio/revision_queue.json", rows)


# The text jobs that wait in the revision queue, and the key of the row that writes the outline's remaining episodes.
QUEUED_TEXT_ACTIONS = {"revise", "episodes"}
SERIES_KEY = "episodes"


def revision_key(row):
    """A waiting row's key: its episode for a revision, SERIES_KEY for the outline's remaining episodes (D-192)."""
    return SERIES_KEY if (row.get("data") or {}).get("action") == "episodes" else row.get("episode")


def revision_request(payload):
    """A fingerprint of what a revision asks for: the episode, the feedback and the length."""
    return digest([payload.get("episode"), str(payload.get("message", "")).strip(), payload.get("minutes")])


def revision_queue_view(rows):
    """The waiting rows as the reader and the series page show them: what, place, length and the feedback."""
    return [{"episode": row.get("episode"), "key": revision_key(row),
             "action": (row.get("data") or {}).get("action", "revise"), "position": number,
             "queued_at": row.get("queued_at"), "minutes": (row.get("data") or {}).get("minutes"),
             # Whole, not its first 240 characters: a removed row takes its feedback with it.
             "message": str((row.get("data") or {}).get("message", "")),
             **(queue_error(row) if row.get("error") else {})}
            for number, row in enumerate(rows, 1)]


# The stopped script jobs the user let the waiting revisions pass (Studio.revision_queue, ``release``).
REVISIONS_RELEASED = Path("studio") / "revisions_released.json"


def released_jobs(root):
    rows = (read_json(root / REVISIONS_RELEASED, {}) or {}).get("job_ids")
    return [row for row in rows if isinstance(row, str)] if isinstance(rows, list) else []


def revisions_holder(root):
    """The stopped script job that holds the project's waiting revisions, or None. A new script job takes job.json and
    supersedes a paused job of its own lane (park), so a queued revision started over a stopped run would take its
    stop card and decisions with it; the queue waits until the run is resumed and done, or until the user lets it go
    on past exactly this job (review 2026-12-23: a run that can never be resumed held the queue for good, and the
    only way on was to remove the rows with their feedback)."""
    released = released_jobs(root)
    for path in (root / "studio/job.json", root / "studio/paused_script.json"):
        job = read_json(path, {}) or {}
        if job.get("status") in ATTENTION and lane(job) == "script" and job.get("id") not in released:
            return job
    return None


def revisions_held(root):
    """Whether a stopped script run of the project holds the waiting revisions (revisions_holder)."""
    return revisions_holder(root) is not None


# What of a project can need a key, in the order the reminder names them (web/app.js KEY_NEED_TEXT), and which key.
KEY_NEEDS = ("google_audio", "elevenlabs_audio", "gemini_audio", "jev", "openrouter_text", "anthropic_text",
             "perplexity_search")
NEED_KEYS = {"google_audio": "google", "elevenlabs_audio": "elevenlabs", "gemini_audio": "openrouter",
             "jev": "openrouter", "openrouter_text": "openrouter", "anthropic_text": "anthropic",
             "perplexity_search": "perplexity"}


def audio_key(audio):
    """The key a recording with ``audio`` speaks with: "google", "elevenlabs", "openrouter", or None for local Qwen."""
    return {"google_gemini_tts": "google", "elevenlabs_tts": "elevenlabs",
            "openrouter_gemini_tts": "openrouter"}.get(audio.provider)


def key_needs(root, config):
    """What of this project needs a key: Gemini through Google (the Google key) or through OpenRouter as its audio
    route, Jev in the gap probe of its new script runs, an OpenRouter text model (Studio.key_reminder)."""
    needs = []
    provider = selected_audio(root, config).provider
    if provider == "google_gemini_tts":
        needs.append("google_audio")
    if provider == "elevenlabs_tts":
        needs.append("elevenlabs_audio")
    if provider == "openrouter_gemini_tts":
        needs.append("gemini_audio")
    if jev_probe_enabled(root):
        needs.append("jev")
    provider = (studio_settings.text_data(root, TextChoice().model_dump()) or {}).get("provider")
    if provider == "openrouter":
        needs.append("openrouter_text")
    if provider == "claude_api":
        needs.append("anthropic_text")
    if studio_settings.web_search(root) == "perplexity":
        needs.append("perplexity_search")
    return needs


def billed_text(provider, action, web_search="model"):
    """Whether ``action`` with a text model of ``provider`` bills a key and so needs a money limit (D-146). A research
    run on OpenRouter searches on the subscriptions unless Perplexity searches (D-151), which bills its key."""
    if web_search == "perplexity" and action in {"research", "plan", "script", "episode", "episodes", "revise"}:
        return True
    return provider == "claude_api" or (provider == "openrouter" and action != "research")


def kept_local_sources(root, saved, requested):
    """The project's local sources after a save from the browser. Paths outside the project come only from disk, as
    the runtime does; the browser may name files inside the project's inputs/, the Studio's own uploads. A device in
    the home network can otherwise point a research run at any file on this computer (2026-10-02). An unchanged list
    stays exactly as saved, so no brief hash moves."""
    inputs = (root / "inputs").resolve()

    def own(value):
        if not isinstance(value, str) or not value.strip() or Path(value).is_absolute() or Path(value).drive:
            return False
        try:
            return (root / value).resolve().is_relative_to(inputs)
        except (OSError, ValueError):
            return False
    if list(requested) == list(saved):
        return list(saved)
    kept = [value for value in requested if value in saved or own(value)]
    return list(dict.fromkeys(kept + [value for value in saved if value not in kept and not own(value)]))


def reading_expression(root, episode, script_hash, *, backchannels=False):
    """The inline tags placed for an episode's current script (episode_audio.tag_episode), for reading and approval;
    with the listener reactions of a Google recording when ``backchannels``."""
    saved = saved_expression(root, episode, script_hash, backchannels=backchannels)
    if saved is None:
        return None
    rows = [{"segment_id": key, "text": text, "spoken": (saved.get("spoken") or {}).get(key, "")}
            for key, text in saved["segments"].items() if isinstance(text, str)]
    return {"tags": sum(len(TAG.findall(row["text"])) for row in rows),
            "backchannels": sum(len(BACKCHANNEL.findall(row["text"])) for row in rows), "segments": rows,
            "rejected": saved.get("rejected", ""), "placed_at": saved.get("placed_at"),
            "hash": file_hash(root / "episodes" / episode / "expression.json")}


def publish_view(root, folder):
    """What the recording page shows of an episode's companion kit (publish_kit.saved_kit): the two descriptions to copy
    and their notes, kept while the files it depends on are unchanged; None while there is no current kit."""
    latest = read_json(folder / "audio_latest.json", {}) or {}
    kits = [folder / "publish/kit.json"]
    if isinstance(latest.get("run_id"), str) and re.fullmatch(r"[A-Za-z0-9_]+", latest["run_id"]):
        kits.append(root / "exports" / folder.name / latest["run_id"] / "publish/kit.json")

    def compute():
        kit = saved_kit(root, folder.name)
        if kit is None:
            return None
        text = read_text(root / kit["folder"] / "description.txt") if (root / kit["folder"] / "description.txt").is_file() else ""
        return {"folder": kit["folder"], "short": kit["descriptions"]["short"], "description": text.rstrip("\n"),
                "characters": kit["description"]["characters"], "limit": kit["description"]["limit"],
                "sources_listed": kit["description"]["sources_listed"], "sources_total": kit["description"]["sources_total"],
                "chapter_problems": kit.get("chapter_problems") or [], "recorded": kit.get("recording") is not None}
    return memo(("publish_kit", str(folder)), [folder / "script.yaml", folder / "episode_plan.yaml",
                                               folder / "audio_latest.json", folder / "latest.json", *kits], compute)


def podcast_kit_view(root):
    """What the recording page shows of the whole podcast's kit (publish_kit.saved_podcast_kit): its descriptions for
    Spotify and Apple Podcasts to copy, each with its length and limit, and what the transcript and the source list
    cover; ``{"outdated": True}`` while a kit exists that no longer covers the published episodes and their latest
    recordings, or one of an older layout; None while there is none."""
    folders = [folder for folder in sorted((root / "episodes").glob("ep_*")) if (folder / "script.yaml").is_file()]
    kit_file = root / PODCAST_FOLDER / "kit.json"

    def compute():
        kit = saved_podcast_kit(root)
        if kit is None:
            return {"outdated": True} if kit_file.is_file() else None
        def stored(name):
            path = root / PODCAST_FOLDER / name
            return read_text(path).rstrip("\n") if path.is_file() else ""
        return {"folder": PODCAST_FOLDER, "spotify": stored("description_spotify.txt"),
                "spotify_characters": kit["spotify"]["characters"], "spotify_limit": kit["spotify"]["limit"],
                "description": stored("description.txt"),
                "characters": kit["description"]["characters"], "limit": kit["description"]["limit"],
                "episodes": kit["transcript"]["episodes"], "recorded": kit["transcript"]["recorded"],
                "sources_total": len(kit["sources"])}
    watched = [kit_file, root / "episodes/latest.json"]
    for folder in folders:
        watched += [folder / "script.yaml", folder / "episode_plan.yaml", folder / "audio_latest.json",
                    folder / "latest.json"]
    return memo(("podcast_kit", str(root), tuple(folder.name for folder in folders)), watched, compute)


def project_job(main, jobs, parked):
    """The job a project shows. A running or paused main job stays the project's job: a later audio job must not hide
    its decision, and a parked run waits behind a finished chat, check or job of another lane."""
    candidates = [job for job in [main, *jobs] if job]
    latest = max(candidates, key=lambda job: (job["status"] == "running", job.get("started_at", "")), default=None)
    if main and (main["status"] == "running" or (main["status"] in ATTENTION and main.get("run"))):
        return main
    if parked:
        return parked
    if main and main["status"] in ATTENTION:
        return main
    return latest


def episode_view(folder, table, table_key, language):
    """What a published episode's page shows from its script and its audio decision, kept while script.yaml,
    script.md and audio_review.yaml are unchanged: parsing and hashing every script on each poll was much of a page's
    cost (2026-10-02). Read-only for callers."""
    script_file, decision_file = folder / "script.yaml", folder / "audio_review.yaml"

    def compute():
        script = EpisodeScript.model_validate(read_yaml(script_file))
        # The audio decision, not the last run report, holds what the operator set by hand.
        decision = read_yaml(decision_file) if decision_file.is_file() else {}
        script_hash = file_hash(script_file)
        # A form set for a sentence a revision changed is shown for checking and not spoken (fitting_overrides).
        overrides, stale = fitting_overrides(decision, script, script_hash)
        # Estimated at the words a minute its run wrote it at (D-184): 130 for a run before 2026-11-01.
        try:
            run_id = json.loads((folder / "latest.json").read_text(encoding="utf-8"))["run_id"]
            rate = run_rate(manifest_path(folder.parent.parent, run_id).parent)
        except (OSError, ValueError, KeyError, TypeError):
            rate = SPOKEN_WORDS_PER_MINUTE
        metrics = script_metrics(script, rate)
        # The length the episode was written for, which a revision keeps unless the reader gives another
        # (scripting.revision_minutes).
        plan = read_yaml(folder / "episode_plan.yaml") if (folder / "episode_plan.yaml").is_file() else {}
        planned = plan.get("target_minutes") if isinstance(plan, dict) else None
        return {"script": script.model_dump(), "hash": script_hash,
                "readable_hash": file_hash(folder / "script.md"), "metrics": metrics,
                "planned_minutes": planned if isinstance(planned, (int, float)) else None,
                "spoken_overrides": overrides, "spoken_stale": stale,
                # Computed from the published text, the table and the overrides, with no model
                # call, so a reader sees the difficult tokens before the first audio run.
                "pronunciation": pronunciation_report(script, table, language=language, overrides=overrides),
                # What a recording of this text sends to speech: the characters the voices hear (table and overrides
                # applied, without tags) and the estimated length, shown before a paid recording. No price: it
                # cannot be checked offline.
                "speech": {"characters": sum(len(spoken_text(segment, table, overrides)) for segment in script.segments),
                           "minutes": metrics["estimated_minutes"]},
                "listening_note": decision.get("listening_note", ""),
                "human_listening_reviewed": bool(decision.get("human_listening_reviewed"))}
    return memo(("episode", str(folder), table_key, language),
                [script_file, folder / "script.md", decision_file, folder / "latest.json", folder / "episode_plan.yaml"],
                compute)


# Each key's attribute on the Studio, and the environment variable a server may carry it in instead (D-167).
KEY_ATTRIBUTES = {"openrouter": "key", "google": "google_key", "anthropic": "anthropic_key",
                  "perplexity": "perplexity_key", "core": "core_key", "elevenlabs": "elevenlabs_key"}
KEY_VARIABLES = key_store.KEY_VARIABLES  # one list for the Studio, the subscription CLIs' environment and the logs


def valid_key(value) -> bool:
    """A key the Studio takes: printable ASCII without spaces, at most 512 characters; empty removes one."""
    return isinstance(value, str) and len(value) <= 512 and not any(ord(c) < 33 or ord(c) > 126 for c in value)


class Studio:
    def __init__(self, workspace: Path, vault=None):
        self.workspace = workspace.resolve()
        self.projects = self.workspace / "projects"
        self.token = secrets.token_urlsafe(32)
        self.key = ""  # The OpenRouter key: text, Jev and OpenRouter speech.
        self.google_key = ""  # The Google key: Gemini speech through Google (google_speech).
        self.anthropic_key = ""  # The Anthropic key: Claude on the user's API key (claude_api, D-145).
        self.perplexity_key = ""  # The Perplexity key: the web search through Perplexity (D-151).
        self.core_key = ""  # CORE's free key: free copies of blocked sources (sources.core_copies, D-167).
        self.elevenlabs_key = ""  # The ElevenLabs key: speech through ElevenLabs (elevenlabs_speech, D-176).
        # The credential store that keeps the keys across restarts (key_store.Vault, D-167): only ``pla studio`` opens
        # it; without one, and on a system without a store, the keys stay in memory only.
        self.vault, self.vault_ready = vault, False
        self.vaulted = set()  # the kinds whose key in memory the store holds too
        self.mutex = threading.RLock()
        self.workers = {}  # project root -> (process, uses the GPU) of its main job
        self.audio_processes = {}
        self.scheduler = None
        self.checking = threading.Lock()  # one workspace_check at a time
        # Reachable from the home network too (``pla studio --lan``); the port is the one actually bound.
        self.lan, self.port = False, None
        # Restart when idle (restart_when_idle): the code this server started with, the user's request, and the
        # hook serve() sets to stop the server so it can start again.
        self.instance = uuid.uuid4().hex
        self.code_stamp = code_fingerprint()
        self.restart_requested = self.restarting = False
        # Set once the Studio is being quit: from then on nothing starts any more (``closing``).
        self.stopping = False
        # Workers of the Studio before this one that still run (note_earlier_workers): they count in the limits.
        self.earlier = []
        self.restart_hook = None
        # The call that lets the computer sleep again while no stopped run waits (keep_awake_while_waiting).
        self.awake_release = None
        configure_path(self.workspace)

    @property
    def closing(self):
        """Nothing new starts any more: a restart is asked for or under way, or the Studio is being quit."""
        return self.stopping or self.restarting or self.restart_requested

    def root(self, project):
        root = inside(self.projects, identifier(project))
        if not (root / "project.yaml").is_file():
            raise AppError(t("server.project.not_found"), code="unknown_project")
        return root

    def runtime(self):
        settings = RuntimeSettings()
        python = venv_python(self.workspace / ".venv-tts")
        if python.exists():
            settings.tts_python = str(python)
        local = read_json(self.workspace / ".studio/tts-runtime.json", {})
        if local:
            settings = RuntimeSettings.model_validate({**settings.model_dump(), **local})
        if re.fullmatch(r"[a-f0-9]{40}", settings.tts_revision):
            return settings
        # Use the installed, pinned model revision, without copying a pilot's topic.
        for path in sorted(self.projects.glob("*/project.yaml")):
            try:
                runtime = load_project(path.parent).runtime
                if runtime.tts_model == settings.tts_model and re.fullmatch(r"[a-f0-9]{40}", runtime.tts_revision):
                    settings.tts_revision = runtime.tts_revision
                    break
            except (AppError, ValueError):
                continue
        return settings

    def project_list(self):
        projects = []
        for path in sorted(self.projects.glob("*/project.yaml")):
            try:
                identifier(path.parent.name)
                config = load_project(path.parent)
                projects.append({"id": path.parent.name, "topic": config.topic,
                                 "version": project_versions.version_number(path.parent)})
            except (AppError, ValueError):
                continue
        return projects

    def voice_samples(self):
        """The shared Gemini sample library (sample_inventory), hashed again only after a sample file changed: the
        inventory hashes every recording, and every project page asked for it on each poll."""
        files = []
        for language in SAMPLE_TEXTS:
            for voice in GEMINI_VOICES:
                try:
                    path = sample_path(self.projects, voice, language)
                except AppError:
                    continue
                files += [path, path.with_suffix(".json")]
        return memo(("samples", str(self.projects)), files, lambda: sample_inventory(self.projects))

    def elevenlabs_voices(self):
        """The voices of the ElevenLabs account, the account's own first, for choosing two of them (D-176)."""
        if not self.elevenlabs_key_available():
            raise AppError(t("server.elevenlabs.key_required"), code="elevenlabs_key_required")
        return {"voices": account_voices(self.elevenlabs_key or None)}

    def audio_own(self, project, data):
        """Give a project its own audio choice, which holds over the settings page's, or remove it again with
        ``audio`` null (D-177): one podcast spoken by ElevenLabs while the others keep the workspace's route."""
        root = self.root(project)
        config = load_project(root)
        if data.get("audio") is None:
            (root / OWN_AUDIO).unlink(missing_ok=True)
        else:
            raw = dict(data["audio"]) if isinstance(data.get("audio"), dict) else {}
            if raw.get("provider") in REMOTE_PROVIDERS:
                raw.setdefault("expression", True)
            choice = AudioChoice.model_validate(raw)
            # A third host on ElevenLabs needs its voice chosen: refused here, not at the recording (D-179).
            choice.for_hosts(config)
            write_json(root / OWN_AUDIO, choice.model_dump())
        return {"audio_own": own_audio(root) is not None,
                "audio_settings": selected_audio(root, config).model_dump()}

    def pair_sample(self, data):
        """The conversation sample of a Google selection on the settings page (voice_samples.pair_view): its URL and
        whether it exists, made first when ``generate`` asks for it, with one short request on the Google key. ``pace``
        is the sample language's pace from the form (speech.LanguagePace), so a slower English can be heard first."""
        voices, styles, language, pace = data.get("voices"), data.get("styles"), data.get("language"), data.get("pace")
        if (language not in {"de-DE", "en-US"} or not isinstance(voices, dict)
                or not isinstance(styles, (dict, type(None))) or not isinstance(pace, (dict, type(None)))):
            raise AppError(t("server.pair.invalid"), code="invalid_voice")
        view = pair_view(self.projects, voices, styles, language, pace)
        if data.get("generate") is True and not view["ready"]:
            if not self.google_key_available():
                raise AppError(t("server.pair.google_key"), code="google_key_required")
            view = generate_pair(self.projects, voices, styles, language, self.google_key or None, pace=pace)
        return view

    def workspace_check(self):
        """The connection check for a workspace without a project, by its settings: a new user sees what is missing
        before the first project (review 2026-12-23). The programs' own status commands and no model call, one check at
        a time, without the Studio's lock."""
        from .studio_worker import connection_checks
        with self.mutex:
            audio = AudioChoice.model_validate(self.settings_view()["settings"]["audio"])
            runtime = self.runtime()
            keys = {"api_key": self.key, "google_key": self.google_key, "anthropic_key": self.anthropic_key,
                    "perplexity_key": self.perplexity_key, "elevenlabs_key": self.elevenlabs_key}
        with self.checking:
            return {"checks": connection_checks(runtime, audio, {**{name: key or None for name, key in keys.items()},
                                                                 "ui_language": studio_text.current_language()})}

    def bootstrap(self):
        projects = self.project_list()
        return {"app": "podcast-studio", "workspace": str(self.workspace),
                "capabilities": {"text_reasoning_selection": True, "parallel_audio": True,
                                 "project_execution": True, "conversational_setup": True, "project_overview": True,
                                 "podcast_downloads": True, "project_attachments": True, "subscription_auto": True,
                                 "light_status": True, "podcast_kit_downloads": True, "project_versions": True,
                                 # The queue's hold, empty and move (D-195): a server before them took a move for a
                                 # removal, and the page is read from disk while an older server still runs.
                                 "audio_queue_controls": True,
                                 # The connection check without a project, and the revision queue's way past a stopped
                                 # run (review 2026-12-23).
                                 "workspace_check": True, "revision_queue_release": True},
                "attachment_limits": {"files": attachments.MAX_FILES, "file_bytes": attachments.MAX_FILE_BYTES,
                                      "docx_bytes": attachments.MAX_DOCX_BYTES, "transfer_bytes": attachments.MAX_TRANSFER_BYTES,
                                      "total_bytes": attachments.MAX_TOTAL_BYTES},
                "parallel_limit": MAX_PARALLEL,
                # New projects start with the automatic subscription choice; saved projects keep studio/text.json.
                "text_defaults": TextChoice(**text_preset("auto_subscriptions")).normalized(),
                "text_catalog": {"codex_models": CODEX_MODELS, "openrouter_models": OPENROUTER_MODELS,
                                 "openrouter_efforts": OPENROUTER_EFFORTS, "presets": TEXT_PRESETS,
                                 "reasoning_efforts": REASONING_EFFORTS, "claude_models": CLAUDE_MODELS,
                                 "claude_efforts": CLAUDE_EFFORTS, "effort_equivalents": EFFORT_EQUIVALENTS,
                                 "auto_candidates": auto_candidates(),
                                 # What a billed run's money limit is set against (cost_estimate, D-146).
                                 "billed_providers": list(BILLED_TEXT_PROVIDERS),
                                 "usd_per_call": [{"kind": kind, "model": model, "usd": usd}
                                                  for (kind, model), usd in DEFAULT_USD_PER_CALL.items()],
                                 "usd_per_call_measured_on": COST_TABLE_MEASURED_ON.isoformat()},
                "token": self.token, "projects": projects, "voices": VOICES,
                "lan": {"enabled": self.lan,
                        "urls": [f"http://{address}:{self.port}" for address in lan_addresses()] if self.lan else []},
                "audio_catalog": audio_catalog(),
                "voice_samples": self.voice_samples(),
                **self.key_states(),
                "server": self.server_state(), "key_reminder": self.key_reminder(),
                "ui_language": {"setting": studio_text.setting(self.workspace),
                                "language": studio_text.current_language()},
                # What a trial project („Probelauf“, D-157) is limited to: the new-project page shows it beside the
                # trial option instead of numbers of its own.
                "trial": trial_facts(),
                "defaults": TopicBrief(topic="Neues Podcast-Projekt", runtime=self.runtime(),
                                      voice_profile={"host_a": "Aiden", "host_b": "Vivian"}).model_dump(mode="json")}

    def key_available(self):
        return bool(self.key or os.environ.get("OPENROUTER_API_KEY"))

    def google_key_available(self):
        return bool(self.google_key or os.environ.get("GEMINI_API_KEY"))

    def anthropic_key_available(self):
        return bool(self.anthropic_key or os.environ.get("ANTHROPIC_API_KEY"))

    def perplexity_key_available(self):
        return bool(self.perplexity_key or os.environ.get("PERPLEXITY_API_KEY"))

    def core_key_available(self):
        return bool(self.core_key or os.environ.get("PLA_CORE_API_KEY"))

    def elevenlabs_key_available(self):
        return bool(self.elevenlabs_key or os.environ.get("ELEVENLABS_API_KEY"))

    def stored_keys(self):
        """Every key this server holds, for redaction."""
        return tuple(key for key in (self.key, self.google_key, self.anthropic_key, self.perplexity_key, self.core_key,
                                     self.elevenlabs_key) if key)

    def load_stored_keys(self):
        """Take every key the credential store holds (D-167); a missing or refusing store gives none."""
        if self.vault is None:
            return
        self.vault_ready = self.vault.available()
        for kind, value in self.vault.load().items():
            if kind in KEY_ATTRIBUTES and value and valid_key(value):
                add_secret(value)
                setattr(self, KEY_ATTRIBUTES[kind], value)
                self.vaulted.add(kind)

    def set_key(self, kind, value):
        """Hold a key for this session and keep it in the credential store, or remove it from both when empty."""
        add_secret(value)
        setattr(self, KEY_ATTRIBUTES[kind], value)
        stored = self.vault is not None and self.vault_ready and self.vault.save(kind, value)
        if value and stored:
            self.vaulted.add(kind)
        else:
            self.vaulted.discard(kind)

    def key_source(self, kind):
        """Where the key of ``kind`` comes from: ``vault``, ``session`` (memory only), ``environment`` or None."""
        if getattr(self, KEY_ATTRIBUTES[kind]):
            return "vault" if kind in self.vaulted else "session"
        return "environment" if os.environ.get(KEY_VARIABLES[kind]) else None

    def key_states(self):
        return {"key_available": self.key_available(), "google_key_available": self.google_key_available(),
                "anthropic_key_available": self.anthropic_key_available(),
                "perplexity_key_available": self.perplexity_key_available(),
                "core_key_available": self.core_key_available(),
                "elevenlabs_key_available": self.elevenlabs_key_available(),
                "key_sources": {kind: self.key_source(kind) for kind in KEY_ATTRIBUTES}, "key_vault": self.vault_ready}

    def audio_key_available(self, audio):
        """Whether the key a recording with ``audio`` needs is there; local Qwen needs none."""
        key = audio_key(audio)
        return key is None or {"google": self.google_key_available, "elevenlabs": self.elevenlabs_key_available}.get(
            key, self.key_available)()

    def key_reminder(self):
        """What needs a key while that key is missing, as ``[{"need", "projects", "key"}]`` over every project
        (key_needs); empty once the keys are there. The Studio keeps the keys in memory only, so after every restart
        the pages remind of them until they are entered again (the user's wish, 2026-10-04: Jev had gone without a key
        unnoticed, and a fresh page after a restart said nothing)."""
        missing = {key for key, available in (("openrouter", self.key_available()),
                                              ("google", self.google_key_available()),
                                              ("elevenlabs", self.elevenlabs_key_available()),
                                              ("anthropic", self.anthropic_key_available()),
                                              ("perplexity", self.perplexity_key_available())) if not available}
        if not missing:
            return []
        needs = {}
        for item in self.project_list():
            try:
                root = self.root(item["id"])
                config = load_project(root)
                for need in key_needs(root, config):
                    if NEED_KEYS[need] in missing:
                        needs.setdefault(need, []).append(config.topic)
            except (AppError, ValueError, OSError, KeyError):
                continue
        return [{"need": need, "projects": needs[need], "key": NEED_KEYS[need]} for need in KEY_NEEDS if need in needs]

    def job(self, root, *, audio_job_id=None, path=None, light=False):
        """A job as the pages show it. ``light`` is the project card's view (overview): no live output, assignment,
        previews or provider details."""
        path = path or (audio_job_path(root, audio_job_id) if audio_job_id else root / "studio/job.json")
        data = read_json(path)
        if data and data["status"] == "running":
            owner = self.audio_processes.get(audio_job_id) if audio_job_id else None
            owned = (owner is not None and owner[1] == root and owner[0].poll() is None) if audio_job_id else (
                self.worker(root) is not None)
            if not owned:
                # The worker may have written its final result just before poll() observed exit.
                data = read_json(path)
                if data["status"] == "running":
                    data = self.vanished(root, path, data, audio_job_id)
            run = data.get("run")
            if run:
                work = manifest_path(root, run["run_id"]).parent
                text_run = run.get("kind") in {"script", "research"}
                # A research or script view is built from the run folder below; its progress.json, megabytes for a
                # research run, is read only when that view is unavailable.
                progress = None if text_run else read_json(work / "progress.json")
                nested_path = inside(root, progress["chapter_progress"]) if (progress or {}).get("chapter_progress") else None
                if (owned or data.get("external")) and data["status"] == "running":
                    # Research and script workers rewrite progress.json when it changes and at least once a minute;
                    # audio writes it per chapter and the chapter's own file per segment. The newest is the heartbeat.
                    stamps = [started.timestamp()] if (started := parse_iso(data.get("started_at"))) else []
                    for candidate in filter(None, (work / "progress.json", nested_path)):
                        try:
                            stamps.append(candidate.stat().st_mtime)
                        except OSError:
                            pass
                    if stamps:
                        data["heartbeat_age_seconds"] = max(0, int(time.time() - max(stamps)))
                if progress and "total_segments" in progress:
                    if nested_path:
                        nested = read_json(nested_path, {}) or {}
                        progress["completed_segments"] = min(progress["total_segments"],
                            progress["completed_segments"] + nested.get("completed_segments", nested.get("completed", 0)))
                        if nested.get("status"):
                            progress["tts_status"] = nested["status"]
                    data["progress"] = progress
        if data and (data.get("run") or {}).get("kind") in {"script", "research"}:
            from .studio_progress import safe_script_progress
            # Calls an earlier, stopped worker left open are not the running job's calls.
            progress = safe_script_progress(root, data["run"], data.get("started_at") if data.get("status") == "running" else None,
                                            light=light)
            if progress:
                data["progress"] = progress
            elif data.get("status") == "running":
                # The last snapshot the worker published, while the run folder is momentarily unreadable.
                saved = read_json(manifest_path(root, data["run"]["run_id"]).parent / "progress.json")
                if isinstance(saved, dict) and "total_segments" in saved:
                    data["progress"] = saved
        if data and audio_job_id is None and not light and data.get("status") == "running" and writes_series(data):
            # The episodes the series works on beside the one the job shows (series_chain, D-293).
            series = series_state(root)
            if series.get("outline") == job_outline(root, data):
                data["series_ahead"] = [{key: row.get(key) for key in ("episode", "state")}
                                        for row in series.get("runs") or [] if row.get("state") != "stopped"
                                        and row.get("run_id") != (data.get("run") or {}).get("run_id")]
                data["series_stopping"] = series.get("stopping") is True
        if data and (data.get("run") or {}).get("kind") in {"script", "research"} and not light:
            run = data["run"]
            work = manifest_path(root, run["run_id"]).parent
            request = "script_request.json" if run["kind"] == "script" else "research_request.json"
            saved = read_json(work / request, {}).get("text_generation")
            data["text_generation"] = text_switch(work, run.get("input_hash"), saved)
            # Every text run may continue with another provider (approve_text_switch); the page names the current one.
            data["text_switched"] = data["text_generation"] != saved
            data["text_switchable"] = True
            data["text_switch_choice"] = switch_choice(data["text_generation"])
            data["provider_choice"] = latest_provider_choice(work)
        if data and (data.get("run") or {}).get("kind") in {"script", "research"} and data.get("status") in {"blocked", "failed"}:
            # Whether "Mit neuen Anläufen fortsetzen" would be accepted now: a step spent its corrections and no
            # approval reset them yet. Kept while the run and its records of fresh attempts are unchanged. The light
            # view carries it too, for the overview card's one-click step (cardNextAction).
            run = data["run"]
            work = manifest_path(root, run["run_id"]).parent
            data["fresh_attempts"] = memo(("fresh_attempts", str(work)),
                [work / name for name in ("run_manifest.yaml", "fresh_attempts.json", "series_repair.json")],
                lambda: fresh_attempts_available(root, run["run_id"]))
        if data and audio_job_id is None:
            # Announced only where the scheduler acts: the project's main job with a run to resume.
            plan = auto_resume(data)
            if plan:
                data["auto_resume_kind"] = plan[0]
                if plan[1]:
                    data["auto_resume_at"] = plan[1]
                else:
                    data["auto_resume_exhausted"] = True
        if data and audio_job_id is None and data.get("status") == "blocked":
            # Announced where the scheduler acts on it: an allowance the user set ahead (studio_allowances).
            data["allowance"] = studio_allowances.pending(root, data, stop_code(data)[0])
        return self.readable(root, data) if data else data

    def parked_jobs(self, root, light=False):
        """Paused jobs moved aside by jobs of other lanes while their runs are still open, newest stop first."""
        rows, seen = [], set()
        for path in parked_paths(root):
            data = read_json(path)
            run_id = ((data or {}).get("run") or {}).get("run_id")
            if not run_id or run_id in seen or not manifest_path(root, run_id).is_file():
                continue
            if read_yaml(manifest_path(root, run_id)).get("status") == "completed":
                continue
            seen.add(run_id)
            rows.append(self.job(root, path=path, light=light))
        return sorted(rows, key=lambda job: job.get("finished_at") or "", reverse=True)

    def parked_job(self, root, light=False):
        """The newest parked job (parked_jobs), or None."""
        return next(iter(self.parked_jobs(root, light)), None)

    def vanished(self, root, path, data, audio_job_id):
        """A job still marked running whose worker this server does not own. A worker an earlier Studio started may
        still run: it holds the project lock, or its recorded pid still runs. Then the job is shown as running
        elsewhere and nothing is rewritten (2026-10-02: it was written as interrupted on every poll, "Fortsetzen" met
        the busy project and "Anhalten" found no job). Otherwise it ended without a result and its run is reset."""
        identity = worker_identity(root, data)
        alive = process_alive(identity)
        if alive:
            return self.external(data, stoppable=True)
        detail = worker_stderr(root, data)
        message = t("server.job.crashed" if detail else "server.job.gone")
        try:
            # The exclusive lock proves that no worker of this project is left; a dead recorded worker needs only the
            # shared one beside the project's other recordings, as a stop does. Only then is the run reset.
            return record_interruption(root, expected_job_id=data.get("id"), audio_job_id=audio_job_id,
                                       message=message, shared=bool(audio_job_id) and alive is False,
                                       crash_detail=detail)
        except AppError as exc:
            if exc.code == "job_changed":
                return read_json(path)
            if exc.code == "project_busy" and alive is None:
                # Without a record of its worker, a held lock is the sign that it still runs.
                return self.external(data, stoppable=False)
            # The recorded worker has ended, but another process holds the project: shown as interrupted, written
            # once the lock is free.
            view = stored_message({**data, "status": "interrupted"}, message)
            if detail:
                view["crash_detail"] = detail
            return view
        except (OSError, ValueError):
            stored_message(data, message).update(status="interrupted")
            if detail:
                data["crash_detail"] = detail
            write_json(path, data)
            return data

    @staticmethod
    def external(data, *, stoppable):
        """A running job whose worker this Studio did not start: shown as running elsewhere, never rewritten."""
        return {**data, "external": True, "external_stoppable": stoppable}

    @staticmethod
    def readable(root, data):
        """The job as a reader sees it: a stop names its code and a message without CLI advice or paths. The Studio's
        own message is shown in the reader's language; a pipeline message keeps its language, which
        ``message_language`` names, so the page shows it inline only in a matching interface (D-152). A budget stop
        names the limit it reached (``stop.limit``)."""
        language = studio_text.current_language()
        own = own_message(data)
        if own is not None:
            data["message"] = own
        if data.get("status") not in {"running", "completed"}:
            code, stage = stop_code(data)
            data["stop"] = {"code": code, "stage": stage, "run_kind": (data.get("run") or {}).get("kind"),
                            **user_text(data.get("message") or "", root, language),
                            "crash_detail": paths_only(data.get("crash_detail"), root)}
            limit = reached_limit(data, code)
            if limit:
                data["stop"]["limit"] = limit
        if data.get("message"):
            shown = user_text(data["message"], root, language)
            data["message"], data["message_language"] = shown["message"], shown["message_language"]
        for gap in data.get("research_gaps") or []:
            if isinstance(gap, dict):
                gap.update({key: clean(gap.get(key), root, language) for key in ("question", "why_needed")})
        return data

    def approve(self, project, data):
        """Explicit run-bound approvals; each writes one receipt and never touches counters or state."""
        root = self.root(project)
        kind = data.get("kind")
        if kind == "chat_calls":
            # The conversation has no run; its allowance is a project setting outside the brief's hash.
            current = chat_limits(root, load_project(root).research_limits).model_calls
            calls = data.get("model_calls")
            if type(calls) is not int or not current < calls <= current + 500:
                raise AppError(t("server.approve.chat_limit"), code="invalid_budget_approval")
            write_json(root / "studio/assistant/limit.json", {"model_calls": calls, "approved_at": now()})
            return {"chat_calls": calls}
        run_id = data.get("run_id") or ((self.job(root) or {}).get("run") or {}).get("run_id")
        if not isinstance(run_id, str):
            raise AppError(t("server.approve.no_run"), code="no_run")
        if kind == "model_calls":
            approval = approve_model_call_limit(root, run_id, data.get("model_calls"), search_rounds=data.get("search_rounds"),
                                                sources=data.get("sources"), cost_usd=data.get("cost_usd"))
            return {"approval": approval.model_dump(mode="json")}
        if kind == "gap":
            approval = approve_research_gap(root, run_id, data.get("task_id"), data.get("reason", ""))
            return {"gap": approval.model_dump(mode="json")}
        if kind == "retry":
            request = approve_research_retry(root, run_id, data.get("task_id"), data.get("hint", ""))
            return {"retry": request.model_dump(mode="json")}
        if kind == "fresh_attempts":
            if self.worker(root) is not None:
                raise AppError(t("server.approve.busy"), code="studio_busy")
            return {"fresh_attempts": approve_fresh_attempts(root, run_id)}
        if kind == "residual":
            finish = approve_residual_finish(root, run_id, data.get("note", ""))
            return {"residual": finish.model_dump(mode="json")}
        if kind == "dispute":
            choice = decide_review_disagreement(root, run_id, data.get("objection_id"), data.get("decision"),
                                                data.get("note", ""))
            return {"dispute": choice.model_dump(mode="json")}
        if kind == "access_gap":
            approval = approve_criterion_gap(root, run_id, data.get("task_id"), data.get("criterion"), data.get("source"),
                                             data.get("reason", ""))
            return {"access_gap": approval.model_dump(mode="json")}
        if kind == "text_switch":
            return {"text_switch": approve_text_switch(root, run_id, data.get("choice", "claude_first"), model=data.get("model"),
                                                       cost_usd=data.get("cost_usd"))}
        if kind == "plan":
            # The receipt binds to the projected plan; a cap asks the next resume to plan again and present anew.
            approval = approve_research_plan(root, run_id, max_tasks=data.get("max_tasks"), source="studio")
            return {"plan": approval.model_dump(mode="json")}
        raise AppError(t("server.approve.unknown"), code="invalid_action")

    def enqueue_audio(self, root, episode, data):
        """Keep an approved recording, or a resumed ElevenLabs one, until a place is free; a newer request for the
        episode replaces it."""
        rows = [row for row in read_queue(root) if row.get("episode") != episode]
        request = {key: value for key, value in data.items() if key not in {"from_queue", "api_key"}}
        # The approval's interface language travels with it, so its start writes in it (start, D-152).
        request["ui_language"] = studio_text.current_language()
        rows.append({"episode": episode, "queued_at": now(), "data": request})
        write_queue(root, rows)
        return {"queued": True, "episode": episode, "position": len(rows), "held": queue_held(root)}

    def enqueue_revision(self, root, request):
        """Keep a revision, or the outline's remaining episodes, asked for while the project works until it is free
        (start_revisions, D-191, D-192). ``request`` is start's checked one (feedback, length); a newer request for
        the same episode, or for the remaining episodes, replaces its row, at the end."""
        row = {"episode": request.get("episode") if request["action"] == "revise" else None, "queued_at": now(),
               # The request's interface language travels with it, so its start writes in it (start, D-152).
               "data": {**request, "ui_language": studio_text.current_language()}}
        rows = [item for item in read_revisions(root) if revision_key(item) != revision_key(row)]
        rows.append(row)
        write_revisions(root, rows)
        return {"queued": True, "episode": row["episode"], "key": revision_key(row), "position": len(rows)}

    def revision_queue(self, project, data):
        """Take a waiting row out of the queue: an episode's revision, or the remaining episodes (``key``). With
        ``release`` the queue goes on past the stopped script job ``job_id`` that holds it (revisions_holder); that
        job's run stays on disk, and a later stop holds the queue again."""
        root = self.root(project)
        if data.get("release") is True:
            holder = revisions_holder(root)
            if holder is not None:
                if not isinstance(holder.get("id"), str) or data.get("job_id") != holder["id"]:
                    raise AppError(t("server.revisions.release"), code="job_changed")
                # A project may hold two stopped script jobs, one of them parked: each is let go by its own click.
                write_json(root / REVISIONS_RELEASED, {"job_ids": [*released_jobs(root), holder["id"]][-20:],
                                                       "released_at": now()})
            return {"revision_queue": revision_queue_view(read_revisions(root)), "revisions_held": revisions_held(root)}
        key = data.get("key", data.get("episode"))
        if not isinstance(key, str):
            raise AppError(t("server.queue.episode"), code="unknown_episode")
        rows = [row for row in read_revisions(root) if revision_key(row) != key]
        write_revisions(root, rows)
        return {"revision_queue": revision_queue_view(rows)}

    def start_revisions(self):
        """Waiting rows start one at a time, in the order asked, once their project is free (D-191): no job and no
        recording of it runs, a place is free, and no stopped script run holds them (revisions_held). Each start
        checks the request again (start's own rules); one refused keeps its reason, and the next one goes on. A row
        of the remaining episodes (D-192) starts as „Alle weiteren Folgen“ would, at its length. While a restart is asked
        for, the rows wait for the new server."""
        started = []
        if self.closing:
            return started
        for path in sorted(self.projects.glob("*/studio/revision_queue.json")):
            root, project = path.parents[1], path.parents[1].name
            with own_trouble(project, "Warteschlange der Überarbeitungen"), self.mutex:
                rows = [row for row in read_revisions(root) if not row.get("error")]
                if not rows or not self.ready_to_start(root):
                    continue
                self.settle(root)  # A run whose worker died holds the queue like any other stopped run.
                if revisions_held(root):
                    continue
                row = rows[0]
                try:
                    self.start(project, {**row["data"], "from_queue": True})
                except (AppError, ValueError, KeyError, TypeError) as exc:
                    if getattr(exc, "code", None) in NOT_NOW:
                        continue
                    saved = read_revisions(root)
                    refuse_row(saved, lambda item: revision_key(item) == revision_key(row), exc)
                    write_revisions(root, saved)
                    logger("studio").warning("Auftrag aus der Warteschlange der Überarbeitungen nicht gestartet (%s): %s",
                                             getattr(exc, "code", type(exc).__name__), exc)
                    continue
                started.append((project, revision_key(row)))
                logger("studio").info("Auftrag aus der Warteschlange der Überarbeitungen gestartet: %s %s", project,
                                      revision_key(row))
        return started

    def audio_queue(self, project, data):
        """Change the recording queue (D-195): hold it or let it go on (``hold``), empty it (``all``), move an episode
        one place up or down (``move``), or take one out. A row taken out loses its approval; a held one keeps it.
        2026-11-10: „alle freigeben“, clicked by mistake on Geld verstehen, queued twelve recordings that could only
        be taken out one by one, when the user first wanted to hear the new voice in the three that had started."""
        root = self.root(project)
        rows = read_queue(root)
        if "hold" in data:
            if not isinstance(data["hold"], bool):
                raise AppError(t("server.queue.action"), code="invalid_action")
            if data["hold"]:
                write_json(root / QUEUE_HOLD, {"held_at": now()})
            else:
                (root / QUEUE_HOLD).unlink(missing_ok=True)
        elif data.get("all") is True:
            rows = []
            write_queue(root, rows)
        else:
            episode = data.get("episode")
            if not isinstance(episode, str):
                raise AppError(t("server.queue.episode"), code="unknown_episode")
            move = data.get("move")
            if move is None:
                rows = [row for row in rows if row.get("episode") != episode]
            elif move in {"up", "down"}:
                index = next((number for number, row in enumerate(rows) if row.get("episode") == episode), None)
                other = None if index is None else index - 1 if move == "up" else index + 1
                if other is not None and 0 <= other < len(rows):
                    rows[index], rows[other] = rows[other], rows[index]
            else:
                raise AppError(t("server.queue.action"), code="invalid_action")
            write_queue(root, rows)
        held = queue_held(root)
        return {"audio_queue": queue_view(rows, held=held), "audio_queue_held": held}

    def start_queued(self):
        """Approved Gemini recordings waiting in a project's queue start in approval order once a place is free.
        Each start checks the approval again (start's own rules): one that no longer holds stays in the queue with
        its reason instead of starting, and one waiting for a place or a key simply waits. A held queue starts
        nothing (D-195), and while a restart is asked for every row waits for the new server."""
        started = []
        if self.closing:
            return started
        for path in sorted(self.projects.glob("*/studio/audio_queue.json")):
            root, project = path.parents[1], path.parents[1].name
            with own_trouble(project, "Warteschlange der Vertonung"), self.mutex:
                if queue_held(root):
                    continue
                for row in [row for row in read_queue(root) if not row.get("error")]:
                    try:
                        ready = self.audio_key_available(selected_audio(root, load_project(root)))
                    except (AppError, ValueError, OSError):
                        ready = False
                    if not ready:
                        break
                    try:
                        self.start(project, {**row["data"], "from_queue": True})
                    except OSError as exc:
                        # A file held or missing for a moment: the row keeps its approval, the next one is tried.
                        logger("studio").warning("Vertonung aus der Warteschlange wartet weiter (%s): %s",
                                                 type(exc).__name__, row.get("episode"), exc_info=exc)
                        continue
                    except (AppError, ValueError, KeyError, TypeError) as exc:
                        if getattr(exc, "code", None) in NOT_NOW:
                            break
                        rows = read_queue(root)
                        refuse_row(rows, lambda saved: saved.get("episode") == row["episode"], exc)
                        write_queue(root, rows)
                        logger("studio").warning("Vertonung aus der Warteschlange nicht gestartet (%s): %s",
                                                 getattr(exc, "code", type(exc).__name__), exc)
                        continue
                    started.append((project, row["episode"]))
                    logger("studio").info("Vertonung aus der Warteschlange gestartet: %s %s", project, row["episode"])
        return started

    def due_resumes(self, now_seconds=None):
        """Paused main jobs whose automatic resume is due (auto_resume): a quota wait past its named reset, a
        transient technical stop past its pause, either with automatic resumes left."""
        current = time.time() if now_seconds is None else now_seconds
        due, seen = [], set()
        for path in sorted([*self.projects.glob("*/studio/job.json"), *self.projects.glob("*/studio/paused_*.json")]):
            project = path.parents[1].name
            with own_trouble(project, "Automatische Fortsetzung"):
                job = read_json(path)
                if not isinstance(job, dict):
                    continue
                plan = auto_resume(job)
                at = parse_iso(plan[1]) if plan and plan[1] else None
                if at is None or at.timestamp() > current:
                    continue
                run_id = job["run"]["run_id"]
                if (project, run_id) in seen:
                    continue
                seen.add((project, run_id))
                count = job.get("auto_resume_count", 0)
                due.append((project, run_id, count if type(count) is int and count >= 0 else 0))
        return due

    def resume_due(self, now_seconds=None):
        started = []
        for project, run_id, count in self.due_resumes(now_seconds):
            with own_trouble(project, "Automatische Fortsetzung"), self.mutex:
                try:
                    if not self.ready_to_start(self.root(project)):
                        continue  # Due again on the next pass, once the project and a place are free.
                    self.start(project, {"action": "resume", "run_id": run_id, "auto_resume_count": count + 1})
                    started.append(project)
                    logger("studio").info("Auftrag automatisch fortgesetzt (Versuch %s): %s", count + 1, project)
                except AppError as exc:
                    logger("studio").warning("Automatische Fortsetzung nicht möglich (%s): %s", exc.code, exc)
        return started

    def resume_after_login(self, now_seconds=None):
        """Research and script runs stopped for an expired subscription login (authentication_required) resume once a
        login check passes (D-155: three such stops of the Sep/Oct series were resumed by hand within two minutes of
        ``claude auth login``). While the project could start, the check runs at most every LOGIN_CHECK_SECONDS per run,
        for the subscriptions the run can use (login_providers), with the CLIs' own status commands and no model call
        (subscriptions.logged_in). The login itself stays the user's. The resume counts like every automatic one, so
        MAX_AUTO_RESUMES bounds resumes that come to nothing (a login the CLI reports valid that the next call refuses)."""
        current = time.time() if now_seconds is None else now_seconds
        started, seen = [], set()
        for path in sorted([*self.projects.glob("*/studio/job.json"), *self.projects.glob("*/studio/paused_*.json")]):
            job = None
            with own_trouble(path.parents[1].name, "Anmeldeprüfung"):
                job = read_json(path)
            if not isinstance(job, dict) or job.get("status") not in {"blocked", "failed"}:
                continue
            run = job.get("run") or {}
            run_id, root, project = run.get("run_id"), path.parents[1], path.parents[1].name
            if (stop_code(job)[0] != "authentication_required" or run.get("kind") not in {"research", "script"}
                    or not isinstance(run_id, str) or (project, run_id) in seen):
                continue
            seen.add((project, run_id))
            count = job.get("auto_resume_count", 0)
            count = count if type(count) is int and count >= 0 else 0
            key = (str(root), run_id)
            if count >= MAX_AUTO_RESUMES or current - LOGIN_CHECKS.get(key, float("-inf")) < LOGIN_CHECK_SECONDS:
                continue
            with self.mutex:
                if not self.ready_to_start(root):
                    continue  # Checked once the run could resume; a busy project costs no check.
            LOGIN_CHECKS[key] = current
            try:
                settings = load_project(root).runtime
                ready = any(subscriptions.logged_in(provider, settings) for provider in login_providers(root, run_id))
            except (AppError, OSError, ValueError) as exc:
                logger("studio").warning("Anmeldeprüfung nicht möglich (%s): %s", getattr(exc, "code", type(exc).__name__), exc)
                continue
            if not ready:
                continue
            with own_trouble(project, "Anmeldeprüfung"), self.mutex:
                try:
                    if not self.ready_to_start(root):
                        continue
                    self.start(project, {"action": "resume", "run_id": run_id, "auto_resume_count": count + 1})
                    started.append(project)
                    logger("studio").info("Anmeldung gültig, Auftrag automatisch fortgesetzt: %s", project)
                except AppError as exc:
                    logger("studio").warning("Fortsetzen nach Anmeldung nicht möglich (%s): %s", exc.code, exc)
        return started

    def ready_to_start(self, root, gpu=False):
        """Whether a main job of this project could start now by start's own rules (no restart or quit pending, the
        project idle and unlocked, a place free), checked before the scheduler commits to anything."""
        if self.closing:
            return False
        try:
            self.idle(root)
        except AppError:
            return False
        places = self.main_jobs()
        return len(places) < MAX_PROJECT_JOBS and not (gpu and any(places))

    def settle(self, root):
        """The project's main job as saved, after one still marked running without a living worker was written as
        interrupted (vanished). Pages did that only when they asked for the project: with none open, a run whose worker
        was killed kept „running“, so neither the revision queue's hold nor park saw a stopped run, and a queued
        revision took its place and its stop card (review 2026-12-23). The caller holds the mutex."""
        path = root / "studio/job.json"
        job = read_json(path, {}) or {}
        if job.get("status") == "running" and self.worker(root) is None:
            # The worker may have written its final result just before its end was observed.
            job = read_json(path, {}) or {}
            if job.get("status") == "running":
                job = self.vanished(root, path, job, None)
        return job

    def settle_jobs(self):
        """The scheduler's first step: settle every project's main job, so the steps after it see what really runs."""
        for path in sorted(self.projects.glob("*/studio/job.json")):
            with own_trouble(path.parents[1].name, "Abgleich der Aufträge"), self.mutex:
                self.settle(path.parents[1])

    def stopped_jobs(self, root):
        """The project's stopped main job and its parked jobs, as saved (job.json first)."""
        rows, seen = [], set()
        for path in [root / "studio/job.json", *parked_paths(root)]:
            job = read_json(path, {}) or {}
            run_id = (job.get("run") or {}).get("run_id")
            if job.get("status") == "blocked" and run_id and run_id not in seen:
                seen.add(run_id)
                rows.append(job)
        return rows

    def start_scheduler(self):
        if self.scheduler is None:
            for step in (self.note_earlier_workers, self.bind_queued_approvals):
                try:
                    step()
                except Exception:  # Neither may keep the Studio from starting.
                    logger("studio").warning("Start: %s übersprungen.", step.__name__, exc_info=True)
            self.scheduler = threading.Thread(target=self._schedule_loop, daemon=True)
            self.scheduler.start()

    def apply_allowances(self):
        """Stopped runs an allowance covers, in job.json or parked: write its approval and resume (studio_allowances).
        The project must be ready to start first, so an approval is never spent on a resume that cannot start; one
        granted whose resume still failed is resumed on a later pass without granting again (2026-10-02: a Gemini
        recording held the project, the allowance was used up and the run never resumed)."""
        started = []
        for path in sorted(self.projects.glob("*/project.yaml")):
            root, project = path.parent, path.parent.name
            if not any(studio_allowances.allowances(root).values()):
                continue
            with own_trouble(project, "Vorab-Erlaubnisse"), self.mutex:
                for job in self.stopped_jobs(root):
                    code = stop_code(job)[0]
                    granted = studio_allowances.awaiting_resume(root, job)
                    if not granted and studio_allowances.pending(root, job, code) is None:
                        continue
                    if not self.ready_to_start(root):
                        break
                    if not granted and not studio_allowances.apply(root, job, code):
                        continue
                    try:
                        self.start(project, {"action": "resume", "run_id": job["run"]["run_id"]})
                    except AppError as exc:
                        logger("studio").warning("Fortsetzen nach Vorab-Erlaubnis nicht möglich (%s): %s", exc.code, exc)
                        break
                    studio_allowances.mark_resumed(root, job.get("id"))
                    started.append(project)
                    logger("studio").info("Vorab-Erlaubnis angewendet und fortgesetzt: %s", project)
                    break
        return started

    def server_state(self):
        return {"instance": self.instance, "stale": code_fingerprint() != self.code_stamp,
                "restart_requested": self.restart_requested, "code_updated_at": code_updated_at(),
                # Today's calls against CORE's daily allowance, once the user has set a key (sources.core_usage).
                "core": core_usage() if self.core_key_available() else None}

    def request_restart(self, data):
        """Restart once nothing runs, so the scheduler and every new job use the current code."""
        if self.restart_hook is None:
            raise AppError(t("server.restart.unavailable"), code="restart_unavailable")
        self.restart_requested = data.get("cancel") is not True
        return {"server": self.server_state()}

    def restart_when_idle(self):
        with self.mutex:
            if (not self.restart_requested or self.restarting or self.restart_hook is None
                    or self.active_workers() or self.active_audio()):
                return False
            # From here on no job starts (start refuses), so the check above stays true until the server stops.
            self.restarting = True
        logger("studio").info("Studio startet mit dem aktuellen Code neu; kein Auftrag läuft.")
        self.restart_hook()
        return True

    @staticmethod
    def run_language(root, run_id):
        """The interface language a stopped run's job was started in (start's ui_language), or None for an older job."""
        for path in [root / "studio/job.json", *parked_paths(root)]:
            job = read_json(path, {}) or {}
            if (job.get("run") or {}).get("run_id") == run_id and job.get("ui_language") in studio_text.LANGUAGES:
                return job["ui_language"]
        return None

    def series_outline(self, root, run_id):
        """The current outline's run id when the stopped script run ``run_id`` was written by "alle weiteren Folgen" (an
        ``episodes`` job, or a resume of one) from that outline and the outline is still approved, else None. Its
        resume, by hand or by the scheduler, then writes the remaining episodes too. 2026-11-04: Orlagau v2's ep_003
        stopped at its review, an allowance resumed it, and ep_004 to ep_013 were never begun."""
        jobs = [read_json(path, {}) or {} for path in [root / "studio/job.json", *parked_paths(root)]]
        if not any((job.get("run") or {}).get("run_id") == run_id and
                   (job.get("action") == "episodes" or job.get("series") is True) for job in jobs):
            return None
        work = self.outline_work(root)
        if work is None or (read_json(work / "plan_approval.json") or {}).get("plan_hash") != self.outline_hash(work):
            return None
        # An episode run copies its outline's series_plan.json byte for byte (scripting.outline_episodes).
        plan = manifest_path(root, run_id).parent / "series_plan.json"
        return work.name if plan.is_file() and file_hash(plan) == file_hash(work / "series_plan.json") else None

    def _schedule_loop(self):
        while True:
            time.sleep(SCHEDULER_INTERVAL_SECONDS)
            for step, failure in ((self.settle_jobs, "Abgleich der Aufträge übersprungen."),
                                  (self.resume_due, "Automatische Fortsetzung übersprungen."),
                                  (self.resume_after_login, "Anmeldeprüfung übersprungen."),
                                  (self.apply_allowances, "Vorab-Erlaubnisse übersprungen."),
                                  (self.start_queued, "Warteschlange der Vertonung übersprungen."),
                                  (self.start_revisions, "Warteschlange der Überarbeitungen übersprungen."),
                                  (self.keep_awake_while_waiting, "Wachhalten übersprungen."),
                                  (self.restart_when_idle, "Neustart übersprungen.")):
                try:
                    step()
                except Exception:  # The scheduler must outlive any single project's trouble.
                    logger("studio").warning(failure, exc_info=True)

    def waiting_projects(self):
        """The projects with a stopped main job, in job.json or parked, that the scheduler resumes by itself
        (waits_for_resume)."""
        found = set()
        for path in sorted([*self.projects.glob("*/studio/job.json"), *self.projects.glob("*/studio/paused_*.json")]):
            try:
                if waits_for_resume(read_json(path)):
                    found.add(path.parents[1].name)
            except (OSError, ValueError):
                continue  # Read again at the next pass.
        return sorted(found)

    def keep_awake_while_waiting(self):
        """Keep the computer awake while a stopped run waits for its automatic resume; True while one does. Until
        2026-11-14 only a running worker held it (studio_worker.keep_awake), so a run waiting for its quota reset, its
        10/30/90-minute pause or the login check let the computer sleep through it (2026-10-02: a reset at 01:20 went
        unused until 09:30). The scheduler's thread calls this on every pass, so on Windows its own thread holds the
        request; PLA_KEEP_AWAKE=0 and CI switch it off as for the workers."""
        waiting = bool(self.waiting_projects())
        if waiting and self.awake_release is None:
            from .studio_worker import keep_awake
            self.awake_release = keep_awake()
        elif not waiting and self.awake_release is not None:
            release, self.awake_release = self.awake_release, None
            release()
        return waiting

    def bind_queued_approvals(self):
        """Rows approved before 2026-12-23 name the whole brief, limits included, so the next change on the settings page
        would refuse them. One that still fits is bound to what an approval covers (storage.approval_hash)."""
        for path in sorted(self.projects.glob("*/studio/audio_queue.json")):
            root = path.parents[1]
            with own_trouble(root.name, "Warteschlange der Vertonung"), self.mutex:
                rows, changed = read_queue(root), False
                config = load_project(root)
                for row in rows:
                    data = row.get("data") or {}
                    if data.get("config_hash") == project_hash(config):
                        data["config_hash"], changed = approval_hash(config), True
                if changed:
                    write_queue(root, rows)

    def note_earlier_workers(self):
        """Remember the workers an earlier Studio of this workspace left running (its window was closed hard; they go on
        by design), each verified by pid and start time. They count in every limit until they end: before, queued
        recordings started beside them, past ElevenLabs' three requests or a second Qwen on the same graphics card
        (review 2026-12-23)."""
        found = []
        for path in sorted([*self.projects.glob("*/studio/job.json"), *self.projects.glob("*/studio/audio_jobs/*.json")]):
            recording = path.parent.name == "audio_jobs"
            root = path.parents[2 if recording else 1]
            with own_trouble(root.name, "Laufende Aufträge"):
                process = self.external_worker(root, path)
                if process is None:
                    continue
                job = read_json(path, {}) or {}
                found.append({"process": process, "root": root, "recording": recording, "episode": job.get("episode"),
                              "provider": job.get("provider"), "gpu": not recording and lane(job) == "audio"})
        self.earlier = found

    def earlier_running(self, *, recording):
        """The rows of note_earlier_workers whose worker still runs: recordings, or main jobs."""
        self.earlier = [row for row in self.earlier if row["process"].poll() is None]
        return [row for row in self.earlier if row["recording"] is recording]

    def active_audio(self):
        return {key: value for key, value in self.audio_processes.items() if value[0].poll() is None}

    def recordings(self):
        """Every running remote recording of this workspace as (project root, episode), an earlier Studio's included."""
        return [(root, episode) for _, root, episode in self.active_audio().values()] + [
            (row["root"], row["episode"]) for row in self.earlier_running(recording=True)]

    def main_jobs(self):
        """Every running main job of this workspace, an earlier Studio's included: whether each uses the GPU."""
        own = self.active_workers()
        return [gpu for _, gpu in own.values()] + [row["gpu"] for row in self.earlier_running(recording=False)
                                                   if row["root"] not in own]

    def active_elevenlabs(self):
        """The running ElevenLabs recordings of every project: the plan counts their requests together."""
        return sum((read_json(audio_job_path(root, job_id), {}) or {}).get("provider") == ELEVENLABS_PROVIDER
                   for job_id, (_, root, _) in self.active_audio().items()) + sum(
            row["provider"] == ELEVENLABS_PROVIDER for row in self.earlier_running(recording=True))

    def active_workers(self):
        return {root: value for root, value in self.workers.items() if value[0].poll() is None}

    def worker(self, root):
        """This server's running main-job process for the project, or None."""
        value = self.active_workers().get(root)
        return value[0] if value else None

    def own_text_job(self, root):
        """True while this server's worker for the project runs a job that never writes exports."""
        if self.worker(root) is None:
            return False
        job = read_json(root / "studio/job.json", {}) or {}
        return job.get("action") in TEXT_ACTIONS or (
            job.get("action") == "resume" and (job.get("run") or {}).get("kind") in {"research", "script"})

    def text_job_holds(self, root):
        """own_text_job for a request that does not hold the mutex: jobs start and end meanwhile."""
        with self.mutex:
            return self.own_text_job(root)

    def diagnostic(self, project, relative):
        """A failure receipt, worker output or run report the Studio names in a stop message, as plain text."""
        root = self.root(project)
        if not isinstance(relative, str) or not DIAGNOSTIC_FILES.fullmatch(relative):
            raise AppError(t("server.file.not_shown"), code="not_found")
        path = inside(root, relative)
        if not path.is_file() or path.stat().st_size > 2_000_000:
            raise AppError(t("server.file.not_found"), code="not_found")
        text = path.read_text(encoding="utf-8", errors="replace")
        for key in self.stored_keys():
            text = text.replace(key, t("server.key_hidden"))
        return text

    def audio_jobs(self, root):
        latest = {}
        for path in (root / "studio/audio_jobs").glob("*.json"):
            job = self.job(root, audio_job_id=path.stem)
            episode = job["episode"]
            if episode not in latest or job["started_at"] > latest[episode]["started_at"]:
                latest[episode] = job
        return sorted(latest.values(), key=lambda job: job["episode"])

    def overview(self):
        """Every project as a card. A card is built from cheap reads (card), not from the project page's detail."""
        projects = []
        for item in self.project_list():
            try:
                projects.append(self.card(item["id"]))
            except (AppError, ValueError, OSError, KeyError):
                projects.append({**item, "unavailable": True, "episodes": []})
        trash = []
        for receipt in (self.workspace / ".studio/trash").glob("*/receipt.json"):
            item = read_json(receipt, {})
            if (receipt.parent / "project/project.yaml").is_file():
                trash.append({"id": receipt.parent.name, "topic": item.get("topic", t("server.trash.untitled")),
                              "deleted_at": item.get("deleted_at")})
        return {"projects": projects, "trash": trash, "server": self.server_state(), "key_reminder": self.key_reminder()}

    def card(self, project):
        """What the overview shows of a project: its job in the light view, its recordings and the step it reached.
        2026-10-02: each poll built every project's full page instead, about 65 MB read and 0.6 s with the mutex held."""
        root = self.root(project)
        config = load_project(root)
        audio = selected_audio(root, config)
        jobs = self.audio_jobs(root)
        main = self.job(root, light=True)
        job = project_job(main, jobs, self.parked_job(root, light=True))
        episodes = self.episode_rows(root, config, audio, full=False)
        planned = self.outline_episodes(root)
        names = self.download_view(root)
        # A card needs the running and stopped recordings only; finished ones made a third of the overview's megabyte.
        return {"id": project, "topic": config.topic, "config_hash": project_hash(config),
                "trial": config.trial, "version": project_versions.version_number(root), "download_zip": names["zip"],
                "job": overview_job(slim_job(job)),
                "audio_jobs": [slim_job(row) for row in jobs if row.get("status") != "completed"],
                "has_research": self.has_research(root), "has_outline": planned is not None,
                "episode_count": len({e["script"]["episode_id"] for e in episodes} | set(planned or ())),
                "script_count": len(episodes),
                "episodes": [{"episode_id": e["script"]["episode_id"], "title": e["script"]["title"],
                              "audio": e["audio"], "audio_current": e["audio_current"],
                              "download_names": [names["files"].get(path) for path in e["audio"]],
                              "audio_stale": e["audio_stale"], "audio_seconds": e["audio_seconds"]} for e in episodes]}

    @staticmethod
    def download_view(root):
        """downloads.download_names: the ZIP's name and each recording's in the podcast's content language (D-153),
        which the page sets as its links' download names. Read again only after the brief, the outline, an episode's
        script or its recording changed, since the overview builds every card each ten seconds; a project whose names
        cannot be read has none, and the page falls back to its own."""
        pointer = read_json(root / "studio/outline.json") or {}
        files = [root / "project.yaml", root / "studio/outline.json",
                 *(folder / name for folder in sorted((root / "episodes").glob("ep_*"))
                   for name in ("script.yaml", "audio_latest.json"))]
        try:
            if isinstance(pointer, dict) and pointer.get("run_id"):
                files.append(manifest_path(root, pointer["run_id"]).parent / "series_plan.json")
        except AppError:
            pass

        def compute():
            try:
                return download_names(root)
            except (AppError, OSError, ValueError, KeyError, TypeError):
                return {"zip": None, "files": {}}
        return memo(("download_names", str(root)), files, compute)

    @staticmethod
    def has_research(root):
        for name in ("research/research_briefing.md", "research/dossier.yaml"):
            try:
                if (root / name).stat().st_size:
                    return True
            except OSError:
                continue
        return False

    @staticmethod
    def research_text(root):
        briefing, dossier = root / "research/research_briefing.md", root / "research/dossier.yaml"

        def compute():
            if briefing.is_file():
                return briefing.read_text(encoding="utf-8")
            if dossier.exists():
                return dossier.read_text(encoding="utf-8")
            return None
        return memo(("research_text", str(root)), [briefing, dossier], compute)

    @staticmethod
    def outline_work(root):
        """The run folder of the current outline, or None without one. The pointer's run holds an outline only while its
        planning stage is completed: a revision or a new draft keeps the replaced plan in series_plan.json until it
        finishes. 2026-10-02: a revision stopped at the output limit kept that plan on the page as if it were current."""
        pointer = read_json(root / "studio/outline.json")
        if not pointer:
            return None
        path = manifest_path(root, pointer["run_id"])
        if not path.is_file() or not (path.parent / "series_plan.json").exists():
            return None
        planning = memo(("outline_planning", str(path)), [path],
                        lambda: ((read_yaml(path) or {}).get("stages") or {}).get("planning") or {})
        return path.parent if planning.get("status") == "completed" else None

    @staticmethod
    def outline_episodes(root):
        """The episode ids of the current outline, or None without one."""
        work = Studio.outline_work(root)
        if work is None:
            return None
        plan = work / "series_plan.json"
        return memo(("outline_episodes", str(plan)), [plan],
                    lambda: [e["episode_id"] for e in (read_json(plan, {}) or {}).get("episodes", [])])

    @staticmethod
    def outline_hash(work):
        """outline_hash, computed again only after one of the files it hashes changed (inputs.json alone is 12-16 MB)."""
        return memo(("outline_hash", str(work)), [work / name for name in
                    ("series_plan.json", "knowledge_model.json", "inputs.json", "script_request.json")],
                    lambda: outline_hash(work))

    def episode_rows(self, root, config, audio, *, full=True):
        """The published episodes; the parts read from the script and its decision are kept while those files are
        unchanged (episode_view). ``full=False`` is the card's view."""
        table = load_forms(root)
        table_key = digest(table.model_dump())
        quality_path = root / "reports/script_quality.yaml"
        # A recording is current only with the project's music, or without it where the project has none (D-189); a
        # broken music file counts as the music it names.
        _, music = project_music(root)
        if music is None and (root / "studio/music.json").is_file():
            try:
                music = stored_music(root)
            except AppError:
                music = None
        reported = None
        if full:
            quality = memo(("quality", str(quality_path)), [quality_path],
                           lambda: read_yaml(quality_path) if quality_path.is_file() else {})
            reported = quality.get("episodes") if isinstance(quality, dict) else None
        rows = []
        for folder in sorted((root / "episodes").glob("ep_*")):
            if not (folder / "script.yaml").exists():
                continue
            row = dict(episode_view(folder, table, table_key, config.language))
            report = read_json(folder / "audio_latest.json", {})
            row["audio"] = [part["audio"] for part in report.get("parts", []) if inside(root, part["audio"]).is_file()]
            # A recording reports the voices of its episode, swapped in an even one when the roles alternate, with the
            # third host's in an episode that has one (episode_audio's voiced, D-179), and the choice as its language
            # speaks it (D-147). Until 2026-11-08 the third host's voice was left out here, so every recording of a
            # three-host project read „geändert: Stimmen“ although it spoke the chosen voices.
            stored = report.get("audio_generation", {"provider": "qwen3_local", "voices": report.get("voices")})
            current = audio.for_language(config.language).model_dump()
            try:
                voices = audio.for_episode(folder.name).for_hosts(
                    config, {segment["speaker_id"] for segment in row["script"]["segments"]}).voices
            except AppError as exc:
                if exc.code != "third_voice_required":
                    raise
                # A three-host project on an ElevenLabs choice without the third voice (D-179): this choice can record
                # nothing, so no recording is current; the page names the missing voice (review 2026-11-14: the
                # page and the overview card failed instead).
                voices = None
            # An MP3 without the AI marking (D-154; every recording before 2026-10-07) is not current either: a montage
            # from the cache adds it, and until then the downloads would hand it out unmarked (review 2026-11-14).
            unmarked = bool(row["audio"]) and memo(
                ("unmarked", str(folder)),
                [folder / "audio_latest.json"] + [inside(root, part["audio"]).parent / "audio_report.json"
                                                  for part in report.get("parts", [])],
                lambda: recording_unmarked(root, report))
            row["audio_current"] = (voices is not None and report.get("script_sha256") == row["hash"]
                and report.get("voices") == voices and same_audio_generation(stored, current)
                and report.get("music") == music and not unmarked)
            # What an older recording differs in, so the page can say why it is not current (D-160).
            row["audio_stale"] = ([] if row["audio_current"] or not row["audio"]
                                  else stale_reasons(report, row["hash"], voices, stored, current, music,
                                                     unmarked=unmarked))
            seconds = report.get("total_seconds") or sum(part.get("duration_seconds") or 0 for part in report.get("parts", []))
            row["audio_seconds"] = round(seconds) if row["audio"] and isinstance(seconds, (int, float)) else None
            if full:
                # What the recording was billed for and what its takes cost (speech_takes); an ElevenLabs recording's come
                # from some fifty small files, which never change.
                row.update(memo(("recording_view", str(folder)), [folder / "audio_latest.json"],
                                lambda: recording_view(root, report)))
                row["review_notes"] = review_notes((reported or {}).get(folder.name))
                row["expression"] = reading_expression(root, folder.name, row["hash"],
                                                       backchannels=audio.provider in PASSAGE_PROVIDERS)
                row["publish_kit"] = publish_view(root, folder)
            rows.append(row)
        return rows

    def delete(self, project, data):
        root = self.root(project)
        if data.get("confirm_id") != project:
            raise AppError(t("server.delete.confirm"), code="delete_confirmation")
        if self.worker(root) is not None or any(value[1] == root for value in self.active_audio().values()):
            raise AppError(t("server.delete.busy"), code="project_busy")
        with project_lock(root):
            config = load_project(root)
            if data.get("config_hash") != project_hash(config):
                raise AppError(t("server.delete.changed"), code="inputs_changed")
            trash_id = uuid.uuid4().hex
            destination = inside(self.workspace / ".studio/trash", trash_id)
            content = destination / "project"
            content.mkdir(parents=True)
            write_json(destination / "receipt.json", {"project": project, "topic": config.topic, "deleted_at": now()})
            try:
                # Keep the open OS lock in place on Windows; move every user
                # artifact into the local trash while CLI writers remain locked out.
                move_contents(root, content, exclude={".pla.lock"})
            except AppError as exc:
                if exc.code == "project_files_locked":
                    content.rmdir()
                    (destination / "receipt.json").unlink()
                    destination.rmdir()
                raise
        return {"deleted": True, "trash_id": trash_id}

    def new_version(self, project, data):
        """The next version of a project beside it (project_versions, D-168): its brief, inputs and choices without its
        runs, with its newest completed research run's sources as a starting library. A job of the old version may
        keep running; only completed runs are copied, and the old version stays as it was."""
        target = project_versions.create_version(self.root(project), runtime=self.runtime())
        return {"id": target.name, "version": project_versions.version_number(target)}

    def restore(self, data):
        trash_id = data.get("trash_id")
        if not isinstance(trash_id, str) or not re.fullmatch(r"[a-f0-9]{32}", trash_id):
            raise AppError(t("server.restore.invalid"), code="invalid_project")
        destination = inside(self.workspace / ".studio/trash", trash_id)
        receipt = read_json(destination / "receipt.json", {})
        root = inside(self.projects, identifier(receipt.get("project")))
        content = destination / "project"
        if not (content / "project.yaml").is_file():
            raise AppError(t("server.restore.missing"), code="unknown_project")
        with project_lock(root):
            if has_artifacts(root):
                raise AppError(t("server.restore.exists"), code="project_exists")
            move_contents(content, root)
        return {"id": root.name, "restored": True}

    def detail(self, project):
        root = self.root(project)
        config = load_project(root)
        audio = selected_audio(root, config)
        execution = settings_execution(root)
        jobs = self.audio_jobs(root)
        main = self.job(root)
        parked = self.parked_jobs(root)
        latest_job = project_job(main, jobs, parked[0] if parked else None)
        chat_budget = read_json(root / "studio/assistant/budget.json", {}) or {}
        recordings = self.recordings()
        active_here = sum(where == root for where, _ in recordings)
        music_view, music = project_music(root)
        limit = MAX_PARALLEL if execution.audio == "parallel" and audio.remote else 1
        available = min(limit - active_here, MAX_PARALLEL - len(recordings))
        if audio.provider == ELEVENLABS_PROVIDER:
            spoken = self.active_elevenlabs()
            available = min(available, MAX_ELEVENLABS_RECORDINGS - spoken)
            if limit > MAX_ELEVENLABS_RECORDINGS:
                limit, active_here = MAX_ELEVENLABS_RECORDINGS, spoken
        table, holder = load_forms(root), revisions_holder(root)
        data = {"id": project, "config": config.model_dump(mode="json"),
                "config_hash": project_hash(config), "host_labels": host_labels(config),
                # What an audio approval binds of the brief: without the limits every project shares (storage).
                "approval_config_hash": approval_hash(config),
                # The version number and the starting library a new version brought along (project_versions).
                "version": project_versions.view(root),
                # Focus questions added since the finished research, which a run can research beside its answers (D-292).
                "extension": research_extension.offer(root, config),
                "text": studio_settings.text_data(root, TextChoice().model_dump()),
                # The settings page's values hold for every project (studio_settings); the page links there.
                "settings_global": studio_settings.load(root) is not None,
                "audio_settings": audio.model_dump(), "audio_hash": digest(audio.model_dump()),
                # The podcast's music (D-189): the approval card names it, and an approval names its hash.
                "music": music_view, "music_hash": music_hash(music),
                # Whether this project speaks with its own audio choice instead of the settings page's (D-177).
                "audio_own": own_audio(root) is not None,
                "style_notes": style_notes(root), "style_notes_hash": digest(style_notes(root)),
                "spoken_forms": table.model_dump(),
                "spoken_forms_hash": digest(table.model_dump()),
                "voice_samples": self.voice_samples(),
                "execution": execution.model_dump(), "execution_hash": digest(execution.model_dump()),
                "jev_probe": jev_probe_enabled(root), "jev_default": jev_probe_state(root)[1],
                "allowances": studio_allowances.summary(root, ((latest_job or {}).get("run") or {}).get("run_id")),
                "server": self.server_state(), "key_reminder": self.key_reminder(),
                "audio_queue": queue_view(read_queue(root), self.audio_key_available(audio), audio_key(audio) or "openrouter",
                                          held=queue_held(root)),
                "audio_queue_held": queue_held(root),
                # Revisions asked for while the project worked (D-191), and whether a stopped run holds them.
                "revision_queue": revision_queue_view(read_revisions(root)), "revisions_held": holder is not None,
                "revisions_held_by": None if holder is None else {
                    "job_id": holder.get("id"), "run_id": (holder.get("run") or {}).get("run_id"),
                    "code": stop_code(holder)[0]},
                # The page queues „Alle weiteren Folgen“ while the project works only on a server that does (D-192).
                "queues_series": True,
                # „Nach dieser Folge anhalten“ on a server that knows it (D-207), and whether the running job was asked.
                "stops_after_episode": True, "stop_after_episode": stop_after_asked(root, main or {}),
                # When the tags a Gemini recording speaks are placed for reading (studio_worker.tag_episodes).
                "expression_progress": read_json(root / "studio/expression/progress.json", None),
                "audio_jobs": jobs, "audio_capacity": {"limit": limit, "active": active_here, "available": max(0, available)},
                "chat": read_json(root / "studio/chat.json", []), "job": latest_job, "main_job": main,
                # Every paused run of another lane, so each lane's page keeps its own stop card.
                "parked_jobs": parked,
                "chat_budget": {"used": chat_budget.get("model_calls", 0),
                                "limit": chat_limits(root, config.research_limits).model_calls},
                "attachments": attachments.inventory(root),
                # The books and articles blocked questions lack, and the copies the editor provided.
                "works": self.works(root),
                "reader_state": read_json(root / "studio/reader_state.json", {}) or {},
                "outline": None, "episodes": [], "research": None, "run": None}
        proposal = next((item for item in reversed(data["chat"]) if item.get("role") == "assistant"), None)
        data["proposal_hash"] = digest(proposal) if proposal else None
        data["proposal_current"] = attachments.proposal_current(root, proposal)
        applied = read_json(root / "studio/applied_proposal.json", {})
        # Text, audio and execution are the settings page's since 2026-10-03: a proposal is applied by its brief alone.
        data["proposal_applied"] = bool(proposal and data["proposal_current"] and all(applied.get(key) == data[key] for key in
            ("proposal_hash", "config_hash")))
        work = self.outline_work(root)
        if work is not None:
            # Each episode with the run that published it from this outline, written in order one run at a time, and
            # the series review once all are (D-184).
            rows = outline_rows(root, work.name)
            data["outline"] = {"run_id": work.name, "plan": read_json(work / "series_plan.json"),
                               "hash": self.outline_hash(work), "approval": read_json(work / "plan_approval.json"),
                               "episodes": rows,
                               "next_episode": next((r["episode_id"] for r in rows if r["run_id"] is None), None),
                               "series_review": outline_series_review(root, work.name)}
        data["research"] = self.research_text(root)
        if (root / "runs/latest.json").exists():
            data["run"] = read_yaml(manifest_path(root))
        data["episodes"] = self.episode_rows(root, config, audio)
        data["podcast_kit"] = podcast_kit_view(root) if data["episodes"] else None
        # Each recording's download name beside its path, and the ZIP's (downloads.download_names, D-153).
        names = self.download_view(root)
        for row in data["episodes"]:
            row["download_names"] = [names["files"].get(path) for path in row["audio"]]
        data["download_zip"] = names["zip"]
        run = (main or {}).get("run") or data.get("run")
        data["script_previews"] = script_previews(root, run)
        return data

    @staticmethod
    def works(root):
        """provided_works.overview, read again only after a ledger, the newest run's state or the works changed."""
        ledgers = sorted(root.glob("runs/run_*/research_questions.json"))
        files = [*ledgers, *(path.parent / "question_research/state.json" for path in ledgers[-1:]),
                 root / provided_works.MANIFEST]
        return memo(("works", str(root), tuple(map(str, ledgers))), files,
                    lambda: provided_works.overview(root, provided_works.latest_ledger(root),
                                                    provided_works.latest_state(root)))

    def idle(self, root=None):
        """No job of this project runs, and nobody holds its lock; without a project, no job runs at all."""
        audio = self.active_audio().values()
        busy = (self.worker(root) is not None or any(value[1] == root for value in audio)) if root else (
            bool(self.active_workers()) or bool(audio))
        if busy:
            raise AppError(t("server.project.busy"), code="project_busy")
        if root:
            with project_lock(root):
                pass

    def create(self, data):
        raw, trial = data["config"], data.get("trial") is True
        # A trial without a topic of its own takes the sample topic of its language: a placeholder lets the brief
        # validate, and trial_brief replaces it at once (the new-project page allows an empty topic only for a trial).
        sample = trial and isinstance(raw, dict) and not str(raw.get("topic") or "").strip()
        config = TopicBrief.model_validate({**raw, "topic": "-"} if sample else raw)
        if trial:
            # A trial project (D-157): narrow, one short episode, a few sub-questions. Its small limits come from
            # storage.load_project.
            config = trial_brief(config, sample_topic=sample)
        choice = TextChoice.model_validate(data.get("text", {}))
        choice.kwargs()
        if choice.provider == "openrouter":
            from .openrouter import OpenRouterAdapter
            OpenRouterAdapter(config.runtime, model=choice.kwargs()["model"], api_key=self.key or None,
                              max_output_tokens=choice.max_output_tokens, reasoning_effort=choice.reasoning_effort)
        slug = re.sub(r"[^a-z0-9]+", "-", config.topic.lower()).strip("-")[:40] or "podcast"
        slug += "-" + uuid.uuid4().hex[:6]
        root = inside(self.projects, slug)
        # Runtime/executable paths come only from the local server, never a web form or LLM; so do local sources
        # outside the project (kept_local_sources). A new project has none on disk yet.
        config.runtime = self.runtime()
        config.local_sources = kept_local_sources(root, [], config.local_sources)
        self.validate_voices(config)
        audio = AudioChoice.model_validate(data.get("audio_settings", {"voices": config.voice_profile}))
        execution = ExecutionChoice.model_validate(data.get("execution", {}))
        # The first project of a new workspace, one with neither settings nor a project, starts with the pre-approvals
        # its settings page showed (studio_allowances.NEW_WORKSPACE, D-155); every other project keeps the rule as before.
        first = not studio_settings.path_for(self.projects).exists() and not any(self.projects.glob("*/project.yaml"))
        studio_text.remember_auto(self.workspace)
        init_project(root, config)
        write_json(root / "studio/text.json", choice.normalized())
        write_json(root / "studio/audio.json", audio.model_dump())
        write_json(root / "studio/execution.json", execution.model_dump())
        if first:
            studio_allowances.set_allowances(root, studio_allowances.NEW_WORKSPACE)
        default_jev_probe(root, config.language)
        return {"id": slug}

    @staticmethod
    def validate_voices(config):
        third = getattr(config, "third_host", None)
        if any(v not in VOICES for v in [*config.voice_profile.values(), *([third.voice] if third else [])]):
            raise AppError(t("server.voice.qwen"), code="invalid_voice")

    def save_text(self, root, data):
        choice = TextChoice.model_validate(data)
        choice.kwargs()
        if choice.provider == "openrouter":
            from .openrouter import OpenRouterAdapter
            OpenRouterAdapter(load_project(root).runtime, model=choice.kwargs()["model"], api_key=self.key or None,
                              max_output_tokens=choice.max_output_tokens, reasoning_effort=choice.reasoning_effort)
        write_json(root / "studio/text.json", choice.normalized())

    def save(self, project, data):
        root = self.root(project)
        self.idle(root)
        with project_lock(root):
            old = load_project(root)
            if data.get("config_hash") != project_hash(old):
                raise AppError(t("server.save.project_changed"), code="inputs_changed")
            config = TopicBrief.model_validate(data["config"])
            if old.trial or config.trial:
                # A trial stays one short episode (D-157), whatever the page or the editorial partner's proposal asks
                # (review 2026-11-14: a proposal's 180 minutes planned a long series); a page may not drop the flag.
                config = trial_brief(config)
            config.runtime = old.runtime
            config.local_sources = kept_local_sources(root, old.local_sources, config.local_sources)
            self.validate_voices(config)
            current_audio = selected_audio(root, old)
            if "audio_settings" in data and data.get("audio_hash") != digest(current_audio.model_dump()):
                raise AppError(t("server.save.audio_changed"), code="inputs_changed")
            audio = AudioChoice.model_validate(data.get("audio_settings", current_audio.model_dump()))
            execution = settings_execution(root)
            if "execution" in data:
                if data.get("execution_hash") != digest(execution.model_dump()):
                    raise AppError(t("server.save.execution_changed"), code="inputs_changed")
                # The Jev probe has its own switch (jev_probe); a proposal or settings save never sets it.
                execution = ExecutionChoice.model_validate(data["execution"]).model_copy(update={"jev_probe": False})
            if "style_notes" in data:
                notes = data["style_notes"]
                if not isinstance(notes, str) or len(notes) > 20000:
                    raise AppError(t("server.save.notes_long"), code="invalid_request")
                if data.get("style_notes_hash") != digest(style_notes(root)):
                    raise AppError(t("server.save.notes_changed"), code="inputs_changed")
                atomic_text(root / "style_notes.md", notes.strip() + "\n" if notes.strip() else "")
            forms = None
            if "spoken_forms" in data:
                if data.get("spoken_forms_hash") != digest(load_forms(root).model_dump()):
                    raise AppError(t("server.save.forms_changed"), code="inputs_changed")
                forms = SpokenForms.model_validate(data["spoken_forms"])
            write_yaml(root / "project.yaml", config.model_dump(mode="json"))
            if studio_settings.load(root) is None:
                # Without workspace settings the project keeps its own choices, as before 2026-10-03.
                self.save_text(root, data["text"])
                write_json(root / "studio/audio.json", audio.model_dump())
                write_json(root / "studio/execution.json", execution.model_dump())
            if forms is not None:
                # Only a request that carried the table writes it; a notes or voice save leaves it alone.
                write_json(root / "studio/spoken_forms.json", forms.model_dump())
        return {"saved": True}

    def production(self, project, run_id):
        """Calls, time, stops and approvals of one research or script run (production_report)."""
        root = self.root(project)
        work = manifest_path(root, run_id).parent
        manifest = RunManifest.model_validate(read_yaml(work / "run_manifest.yaml")) if (work / "run_manifest.yaml").is_file() else None
        if manifest is None or manifest.kind not in {"research", "script"}:
            raise AppError(t("server.report.no_run"), code="no_run")
        return {"run_id": run_id, "kind": manifest.kind,
                "report": production_report(work, allowance_rows=studio_allowances.allowance_log(root))}

    def allowances(self, project, data):
        """Fresh attempts and extra calls the scheduler may grant this project's runs without asking; refused while the
        settings page sets them for every project, which then holds over this file (studio_allowances.allowances)."""
        root = self.root(project)
        if isinstance(studio_settings.section(root, "allowances"), dict):
            raise AppError(t("server.allowances.workspace"), code="invalid_request")
        return {"allowances": studio_allowances.set_allowances(root, data)}

    def settings_values(self, root=None):
        """The workspace settings as one project sees them (its own files where the workspace sets none), or the
        defaults of a new project without one."""
        if root is None:
            config = TopicBrief(topic="Neues Podcast-Projekt", runtime=self.runtime(),
                                voice_profile={"host_a": "Aiden", "host_b": "Vivian"})
            # A new workspace (neither settings nor a project) shows the pre-approvals its first project gets (create).
            new = not studio_settings.path_for(self.projects).exists() and not any(self.projects.glob("*/project.yaml"))
            return {"text": TextChoice(**text_preset("auto_subscriptions")).normalized(),
                    "audio": AudioChoice(voices=config.voice_profile).model_dump(),
                    "execution": {"text": "sequential", "audio": "sequential"},
                    "allowances": dict(studio_allowances.NEW_WORKSPACE) if new else {"fresh_attempts": 0, "extra_calls": 0},
                    "research_limits": config.research_limits.model_dump(),
                    "text_timeout_seconds": config.runtime.text_timeout_seconds, "web_search": "model",
                    "unpaywall_email": ""}
        # The project's own limits, not a trial's caps: a trial changed last must not make its small limits every
        # project's on the first save of the settings page (D-157).
        config = load_project(root, trial_caps=False)
        execution = settings_execution(root)
        return {"text": TextChoice.model_validate(studio_settings.text_data(root, TextChoice().model_dump())).normalized(),
                "audio": selected_audio(root, config).model_dump(),
                "execution": {"text": execution.text, "audio": execution.audio},
                "allowances": studio_allowances.allowances(root),
                "research_limits": config.research_limits.model_dump(),
                "text_timeout_seconds": config.runtime.text_timeout_seconds,
                "web_search": studio_settings.web_search(root), "unpaywall_email": studio_settings.unpaywall_email(root)}

    def settings_view(self):
        """The settings page: the workspace settings once saved; before that the values of the project changed last,
        which a first save makes every project's (until 2026-10-03 each project had its own)."""
        saved = studio_settings.load_dir(self.projects)
        roots = sorted((path.parent for path in self.projects.glob("*/project.yaml")),
                       key=lambda root: (root / "project.yaml").stat().st_mtime, reverse=True)
        source = None if saved is not None or not roots else roots[0]
        values = (self.settings_values(roots[0]) if roots else self.settings_values()) if saved is None else \
            {**self.settings_values(), **{key: saved[key] for key in studio_settings.SECTIONS if key in saved}}
        return {"settings": values, "hash": digest(values), "global": saved is not None,
                "source_project": source.name if source else None,
                "claude_extra_usage": subscriptions.claude_extra_usage(), **self.key_states(),
                "key_reminder": self.key_reminder(),
                "allowance_choices": {"fresh_attempts": list(studio_allowances.FRESH_ATTEMPT_CHOICES),
                                      "extra_calls": list(studio_allowances.EXTRA_CALL_CHOICES)}}

    def save_settings(self, data):
        """Save the workspace settings for every project (studio_settings). Runs keep what they bound at their start;
        limits and the time limit of one call apply when a run resumes."""
        if data.get("hash") != self.settings_view()["hash"]:
            raise AppError(t("server.settings.changed"), code="inputs_changed")
        values = data.get("settings")
        if not isinstance(values, dict) or set(values) != set(studio_settings.SECTIONS):
            raise AppError(t("server.settings.incomplete"), code="invalid_request")
        choice = TextChoice.model_validate(values["text"])
        normalized = choice.normalized()
        if choice.provider == "openrouter":
            from .openrouter import OpenRouterAdapter
            OpenRouterAdapter(self.runtime(), model=normalized["model"], api_key=self.key or None,
                              max_output_tokens=choice.max_output_tokens, reasoning_effort=choice.reasoning_effort)
        limits = ResearchLimits.model_validate(values["research_limits"])
        if values["web_search"] not in studio_settings.WEB_SEARCH:
            raise AppError(t("server.settings.web_search"), code="invalid_request")
        if (choice.provider in BILLED_TEXT_PROVIDERS or values["web_search"] == "perplexity") and limits.cost_usd is None:
            # A text model billed to a key needs a money limit before any run can use it (D-146).
            raise AppError(t("server.settings.cost_limit"), code="cost_limit_required")
        execution = ExecutionChoice.model_validate(values["execution"])
        timeout = values["text_timeout_seconds"]
        if type(timeout) is not int or not 300 <= timeout <= 14400:
            raise AppError(t("server.settings.timeout"), code="invalid_request")
        address = values["unpaywall_email"].strip() if isinstance(values["unpaywall_email"], str) else None
        if address is None or (address and (len(address) > 254 or not studio_settings.EMAIL.fullmatch(address))):
            raise AppError(t("server.settings.unpaywall_email"), code="invalid_request")
        settings = {"text": normalized, "audio": AudioChoice.model_validate(values["audio"]).model_dump(),
                    "execution": {"text": execution.text, "audio": execution.audio},
                    "allowances": studio_allowances.checked(values["allowances"]),
                    "research_limits": limits.model_dump(),
                    "text_timeout_seconds": timeout, "web_search": values["web_search"], "unpaywall_email": address}
        extra = data.get("claude_extra_usage")
        if not isinstance(extra, bool):
            raise AppError(t("server.settings.claude_extra"), code="invalid_request")
        write_json(studio_settings.path_for(self.projects), {**settings, "changed_at": now()})
        if extra != subscriptions.claude_extra_usage():
            subscriptions.set_claude_extra_usage(extra)
        return self.settings_view()

    def jev_probe(self, project, data):
        """Whether new script runs of this project also ask Jev in the gap probe (jev.py). A running job keeps its
        choice; the switch applies from the next new script run."""
        enabled = data.get("enabled")
        if not isinstance(enabled, bool):
            raise AppError(t("server.jev.switch"), code="invalid_request")
        set_jev_probe(self.root(project), enabled)
        return {"jev_probe": enabled}

    def spoken_override(self, project, data):
        """A per-segment spoken form. It changes only how a segment is read aloud."""
        root = self.root(project)
        episode, segment_id = data.get("episode"), data.get("segment_id")
        spoken = data.get("spoken", "")
        if not isinstance(episode, str) or not re.fullmatch(r"ep_[a-z0-9_]+", episode):
            raise AppError(t("server.episode.unknown"), code="invalid_request")
        if not isinstance(segment_id, str) or not isinstance(spoken, str) or len(spoken) > 4000:
            raise AppError(t("server.spoken.invalid"), code="invalid_request")
        folder = inside(root / "episodes", episode)
        script_file = folder / "script.yaml"
        if not script_file.is_file():
            raise AppError(t("server.episode.unpublished"), code="unknown_episode")
        script = EpisodeScript.model_validate(read_yaml(script_file))
        segment = next((s for s in script.segments if s.segment_id == segment_id), None)
        with self.decision_lock(root, folder):
            decision = read_yaml(folder / "audio_review.yaml") if (folder / "audio_review.yaml").is_file() else {}
            if segment is not None:
                decision = with_override(decision, segment, spoken, load_forms(root))
            elif not spoken.strip() and segment_id in (decision.get("spoken_overrides") or {}):
                # The form of a segment a revision removed can only be dropped.
                decision = {**decision, **{key: {k: v for k, v in decision[key].items() if k != segment_id}
                                           for key in ("spoken_overrides", "spoken_override_texts") if decision.get(key)}}
            else:
                raise AppError(t("server.spoken.segment"), code="invalid_request")
            write_yaml(folder / "audio_review.yaml", decision)
        overrides, stale = fitting_overrides(decision, script, file_hash(script_file))
        return {"episode": episode, "spoken_overrides": overrides, "spoken_stale": stale}

    @staticmethod
    @contextmanager
    def decision_lock(root, folder):
        """The locks an episode's audio decision is written under: the project's shared lock, beside the recordings of
        other episodes, and the episode's own recording lock, which a recording of this episode holds throughout
        (episode_audio). 2026-10-02: the exclusive project lock refused every listening review and spoken form while
        any episode was being recorded."""
        with project_lock(root, shared=True), ExitStack() as locks:
            try:
                locks.enter_context(file_lock(folder / ".audio.lock"))
            except AppError as exc:
                if exc.code != "project_busy":
                    raise
                raise AppError(t("server.episode.recording"), code="episode_busy") from None
            yield

    def listening_review(self, project, data):
        """Record that a human listened, with their note. Nothing sets this automatically."""
        root = self.root(project)
        episode, note = data.get("episode"), data.get("note", "")
        if not isinstance(episode, str) or not re.fullmatch(r"ep_[a-z0-9_]+", episode):
            raise AppError(t("server.episode.unknown"), code="invalid_request")
        if not isinstance(note, str) or len(note) > 4000 or not isinstance(data.get("reviewed"), bool):
            raise AppError(t("server.listening.invalid"), code="invalid_request")
        folder = inside(root / "episodes", episode)
        if not (folder / "audio_review.yaml").is_file():
            raise AppError(t("server.listening.no_decision"), code="unknown_episode")
        with self.decision_lock(root, folder):
            decision = read_yaml(folder / "audio_review.yaml")
            write_yaml(folder / "audio_review.yaml", {**decision, "human_listening_reviewed": data["reviewed"],
                                                     "listening_note": note.strip()})
        return {"episode": episode, "human_listening_reviewed": data["reviewed"]}

    def reader_state(self, project, data):
        """What the editor read and heard on the Studio's pages (D-163): the script state each episode was marked read
        at, where each recording stopped, which were heard to the end, and the playback speed. Studio-only state in the
        project, so it follows the editor from the computer to the phone; no run reads it, and the page keeps nothing
        in browser storage, where a key must never land."""
        root = self.root(project)
        path = root / "studio/reader_state.json"
        saved = read_json(path, {}) or {}
        state = {"read": dict(saved.get("read") or {}), "positions": dict(saved.get("positions") or {}),
                 "heard": dict(saved.get("heard") or {}), "rate": saved.get("rate", 1)}
        if "episode" in data:
            episode, read = data.get("episode"), data.get("read")
            if not isinstance(episode, str) or not re.fullmatch(r"ep_[a-z0-9_]+", episode) or read is not None and (
                    not isinstance(read, str) or len(read) > 128):
                raise AppError(t("server.reader_state.read"), code="invalid_request")
            if read:
                state["read"][episode] = read
            else:
                state["read"].pop(episode, None)
        if "recording" in data:
            recording, seconds = data.get("recording"), data.get("position")
            if (not isinstance(recording, str) or not re.fullmatch(r"exports/[\w./-]+\.mp3", recording) or ".." in recording
                    or seconds is not None and (type(seconds) not in (int, float) or not 0 <= seconds <= 86400)):
                raise AppError(t("server.reader_state.position"), code="invalid_request")
            if data.get("heard") is True:
                state["heard"][recording] = True
                state["positions"].pop(recording, None)
            elif seconds is not None:
                state["positions"][recording] = int(seconds)
        if "rate" in data:
            if type(data["rate"]) not in (int, float) or not 0.5 <= data["rate"] <= 3:
                raise AppError(t("server.reader_state.rate"), code="invalid_request")
            state["rate"] = data["rate"]
        write_json(path, state)
        return {"reader_state": state}

    def apply_proposal(self, project, data):
        root = self.root(project)
        self.idle(root)
        proposal = next((item for item in reversed(read_json(root / "studio/chat.json", []))
                         if item.get("role") == "assistant"), None)
        if not proposal or data.get("proposal_hash") != digest(proposal):
            raise AppError(t("server.proposal.changed"), code="proposal_changed")
        if not attachments.proposal_current(root, proposal):
            raise AppError(t("server.proposal.attachments"), code="proposal_changed")
        chosen = BriefProposal.model_validate({key: value for key, value in proposal.items() if key != "role"})
        config = load_project(root).model_dump(mode="json")
        for key in ("topic", "central_question", "prior_knowledge", "depth_request", "focus_questions", "excluded_topics"):
            config[key] = getattr(chosen, key)
        for key in ("language", "seed_urls", "series_goal"):
            if getattr(chosen, key) is not None:
                config[key] = getattr(chosen, key)
        if chosen.recency_months is not None:
            if chosen.recency_months:
                config["recency_months"] = chosen.recency_months
            else:
                config.pop("recency_months", None)
        config["target_total_minutes"] = chosen.target_total_minutes
        # Text model, audio and execution are set on the settings page for every project (studio_settings, the user's
        # choice of 2026-10-03); a proposal applies its brief and keeps them as saved.
        text_choice = TextChoice.model_validate(studio_settings.text_data(root, {}))
        audio = selected_audio(root, load_project(root))
        execution = settings_execution(root).model_copy(update={"jev_probe": False})
        if audio.provider == "qwen3_local":
            config["voice_profile"] = audio.voices
        result = self.save(project, {"config": config, "config_hash": data.get("config_hash"),
            "text": text_choice.model_dump(), "audio_settings": audio.model_dump(), "audio_hash": data.get("audio_hash"),
            "execution": execution.model_dump(), "execution_hash": data.get("execution_hash")})
        # The audio hash of the choice as saved: selected_audio adds the expression layer a Gemini choice records,
        # and the detail compares against exactly that.
        write_json(root / "studio/applied_proposal.json", {"proposal_hash": digest(proposal),
            "config_hash": project_hash(load_project(root)),
            "audio_hash": digest(selected_audio(root, load_project(root)).model_dump()),
            "execution_hash": digest(execution.model_dump()),
            "text_hash": digest(read_json(root / "studio/text.json"))})
        return result

    def upload(self, project, data):
        root = self.root(project)
        self.idle(root)
        with project_lock(root):
            rows = attachments.add(root, data.get("files"),
                                   secrets=(*self.stored_keys(), os.environ.get("OPENROUTER_API_KEY", ""),
                                            os.environ.get("GEMINI_API_KEY", ""), os.environ.get("ANTHROPIC_API_KEY", ""),
                                            os.environ.get("PERPLEXITY_API_KEY", "")))
        return {"attachments": rows}

    def upload_work(self, project, raw, query):
        """A copy of a published work the editor provides for blocked questions (provided_works). Unlike other
        project inputs it may arrive while a research run works: the files are written whole, and the run reads
        the work at its next pass, without the project lock its worker holds."""
        root = self.root(project)
        ledger = provided_works.latest_ledger(root) or {}
        known = {row.get("id") for row in ledger.get("questions") or []}
        tasks = [task for task in query.get("task", []) if task in known]
        # A refused address the editor fetched in a browser (D-199): the list shows it as uploaded.
        row = provided_works.add(root, raw, citation=(query.get("citation") or [""])[0], tasks=tasks,
                                 source=(query.get("source") or [None])[0])
        return {"work": row, "works": provided_works.overview(root, ledger, provided_works.latest_state(root))}

    def remove_attachment(self, project, data):
        root = self.root(project)
        self.idle(root)
        with project_lock(root):
            rows = attachments.remove(root, data.get("id"))
        return {"attachments": rows}

    def start(self, project, data):
        root = self.root(project)
        if self.stopping:
            # Stopping a job frees its place, and the scheduler's next pass gave it to a queued, paid recording that the
            # same quit then killed (review 2026-12-23).
            raise AppError(t("server.start.stopping"), code="studio_stopping")
        if self.restarting:
            raise AppError(t("server.start.restarting"), code="studio_restarting")
        if self.restart_requested:
            # The user's decision of 2026-11-14: once a restart is asked for, nothing new starts until it happened;
            # queued work waits in its queue for the new server.
            raise AppError(t("server.start.restart_requested"), code="studio_restarting")
        action = data.get("action")
        if action not in {"assistant", "research", *SCRIPT_ACTIONS, "audio", "audio_sample", "audio_samples",
                          "resume", "check", "expression", "publish_kit"}:
            raise AppError(t("server.start.unknown"), code="invalid_action")
        payload = {"action": action, "message": str(data.get("message", ""))[:12000]}
        if action == "research" and data.get("extend") is True:
            # The added focus questions only, beside the finished run's answers (research_extension, D-292).
            extension = research_extension.offer(root, load_project(root))
            if extension is None:
                raise AppError(t("server.start.extension"), code="extension_brief_changed")
            payload["extend"] = extension["run_id"]
        elif action == "research" and data.get("seed_corpus") is True:
            payload["seed_corpus"] = True
        if (self.key and self.key in payload["message"]) or re.search(r"sk-or-[A-Za-z0-9_-]{12,}", payload["message"]):
            raise AppError(t("server.start.credential.openrouter"), code="credential_in_prompt")
        if (self.google_key and self.google_key in payload["message"]) or re.search(r"\bAIza[0-9A-Za-z_-]{20,}", payload["message"]):
            raise AppError(t("server.start.credential.google"), code="credential_in_prompt")
        if ((self.anthropic_key and self.anthropic_key in payload["message"]) or
                re.search(r"sk-ant-[A-Za-z0-9_-]{12,}", payload["message"])):
            raise AppError(t("server.start.credential.anthropic"), code="credential_in_prompt")
        if ((self.perplexity_key and self.perplexity_key in payload["message"]) or
                re.search(r"pplx-[A-Za-z0-9_-]{12,}", payload["message"])):
            raise AppError(t("server.start.credential.perplexity"), code="credential_in_prompt")
        if self.core_key and self.core_key in payload["message"]:
            raise AppError(t("server.start.credential.core"), code="credential_in_prompt")
        if ((self.elevenlabs_key and self.elevenlabs_key in payload["message"]) or
                re.search(r"sk_[0-9a-f]{40,}", payload["message"])):
            raise AppError(t("server.start.credential.elevenlabs"), code="credential_in_prompt")
        text_provider = (studio_settings.text_data(root, TextChoice().model_dump()) or {}).get("provider")
        if (action in {"assistant", "research", *(SCRIPT_ACTIONS - {"replan"}), "expression", "publish_kit"}
                and billed_text(text_provider, action, studio_settings.web_search(root))
                and load_project(root).research_limits.cost_usd is None):
            # Refused before any worker starts; a run would stop at its first call anyway (D-146).
            raise AppError(t("server.start.cost_limit"), code="cost_limit_required")
        remote_episode = remote_provider = None
        if action == "audio_sample":
            if data.get("voice") not in GEMINI_VOICES or data.get("language") not in {"de-DE", "en-US"}:
                raise AppError(t("server.sample.voice"), code="invalid_voice")
            if data.get("approve_sample") is not True:
                raise AppError(t("server.sample.approve"), code="audio_approval_required")
            payload.update(voice=data["voice"], language=data["language"])
        if action == "audio_samples":
            if data.get("language") not in {"de-DE", "en-US"}:
                raise AppError(t("server.samples.language"), code="invalid_voice")
            if data.get("approve_samples") is not True:
                raise AppError(t("server.samples.approve"), code="audio_approval_required")
            payload["language"] = data["language"]
        if action in {"expression", "publish_kit"}:
            # Inline audio tags for reading before approval (episode_audio.tag_episode), or the companion kit for podcast
            # platforms (publish_kit); none named means every episode.
            if action == "publish_kit":
                payload["fresh"] = data.get("fresh") is True
                # The whole podcast's kit instead of the episodes' (publish_kit.build_podcast_kit).
                payload["podcast"] = data.get("podcast") is True
            episodes = data.get("episodes") or []
            if not isinstance(episodes, list) or any(not isinstance(e, str) or not re.fullmatch(r"ep_[a-z0-9_]+", e)
                                                     or not (root / "episodes" / e / "script.yaml").is_file() for e in episodes):
                raise AppError(t("server.start.episodes"), code="unknown_episode")
            payload["episodes"] = episodes
        if action in {"assistant", "replan", "revise"} and not payload["message"].strip():
            raise AppError(t("server.start.feedback"), code="missing_feedback")
        if action in {"replan", "script"}:
            # A stopped draft has no outline to revise or approve; the worker would only stop again (scripting.outline_revision).
            work = self.outline_work(root)
            if work is None:
                raise AppError(t("server.start.plan_required"), code="plan_required")
            payload["run_id"] = work.name
            payload["plan_hash"] = data.get("plan_hash")
            if action == "script" and payload["plan_hash"] != self.outline_hash(work):
                raise AppError(t("server.start.plan_changed"), code="plan_changed")
            if action == "script" and next_episode(root, work.name) is None:
                raise AppError(t("server.start.series_written"), code="series_written")
        if action in {"episode", "episodes", "series_review"}:
            # Episodes are written from the approved outline, one run each, in order (D-184).
            work = self.outline_work(root)
            if work is None:
                raise AppError(t("server.start.plan_required"), code="plan_required")
            if (read_json(work / "plan_approval.json") or {}).get("plan_hash") != self.outline_hash(work):
                raise AppError(t("server.start.outline_approval"), code="plan_approval_required")
            payload["run_id"] = work.name
            remaining = next_episode(root, work.name)
            if action == "series_review" and remaining is not None:
                raise AppError(t("server.start.series_incomplete", episode=remaining), code="series_incomplete")
            if action in {"episode", "episodes"} and remaining is None:
                raise AppError(t("server.start.series_written"), code="series_written")
            if action == "episode" and data.get("episode") is not None:
                if data["episode"] not in (self.outline_episodes(root) or []):
                    raise AppError(t("server.start.episode"), code="unknown_episode")
                payload["episode"] = data["episode"]
        if action in {"audio", "revise"}:
            episode = data.get("episode")
            if not isinstance(episode, str) or not re.fullmatch(r"ep_[a-z0-9_]+", episode):
                raise AppError(t("server.start.episode"), code="unknown_episode")
            payload["episode"] = episode
            if action == "audio":
                rerender = data.get("rerender") is True
                if not rerender and data.get("approve_audio") is not True:
                    raise AppError(t("server.audio.approve"), code="audio_approval_required")
                for key, name in (("script_hash", "script.yaml"), ("readable_hash", "script.md")):
                    text = root / "episodes" / episode / name
                    if not text.is_file():
                        # A new outline moves the earlier series' episodes to the archive (script_artifacts), also
                        # those whose approval still waits.
                        raise AppError(t("server.episode.unpublished"), code="unknown_episode")
                    if data.get(key) != file_hash(text):
                        raise AppError(t("server.audio.script_changed"), code="script_edited")
                    payload[key] = data[key]
                current = load_project(root)
                if not approves_brief(data.get("approval_config_hash") or data.get("config_hash"), current):
                    raise AppError(t("server.audio.inputs_changed"), code="inputs_changed")
                # Bound without the limits every project shares: one saved on the settings page while the approval waits
                # must not refuse it (storage.approval_hash).
                payload["config_hash"] = approval_hash(current)
                data = {**{key: value for key, value in data.items() if key != "approval_config_hash"},
                        "config_hash": payload["config_hash"]}
                if data.get("montage_only") is True and not rerender:
                    # Assemble again what is recorded, for example with the podcast's music: the recorded tags stay.
                    payload["montage_only"] = True
                audio = selected_audio(root, current)
                if data.get("audio_hash") != digest(audio.model_dump()):
                    raise AppError(t("server.audio.audio_changed"), code="inputs_changed")
                # The approval names the podcast's music as the page showed it (D-189); a broken music file refuses.
                music = music_record(root)
                if data.get("music_hash", "") != music_hash(music):
                    raise AppError(t("server.audio.music_changed"), code="inputs_changed")
                payload["music_hash"] = music_hash(music)
                if rerender:
                    # A re-render changes only spoken forms. It starts on the saved approval by the
                    # rule the pipeline applies; without one the reader must approve the text first.
                    # The approval binds the choice as the project's language speaks it (D-147).
                    if not saved_approval(root, episode, payload["script_hash"],
                                          audio_generation_record(audio.for_language(current.language)), music):
                        raise AppError(t("server.audio.no_approval"), code="audio_approval_required")
                    payload["rerender"] = True
                payload["audio_settings"] = audio.model_dump()
                payload["audio_hash"] = data["audio_hash"]
                if audio.remote and audio.expression:
                    # The approval covers the tags the reader saw with the script (tag_episode), or none. A re-render
                    # speaks them too, so it is bound to the tags on the reader's page as well (2026-10-02: after
                    # "Ausdruck neu setzen" a re-render spoke tags nobody had read).
                    # A reading placed for another route or an earlier script counts as none, as on the reader's page.
                    if data.get("expression_hash", "") != reading_hash(root, episode, payload["script_hash"],
                                                                       backchannels=audio.provider in PASSAGE_PROVIDERS):
                        raise AppError(t("server.audio.expression_changed"), code="script_edited")
                    payload["expression_hash"] = data.get("expression_hash", "")
                if audio.remote:
                    remote_episode, remote_provider = episode, audio.provider
        if action in {"revise", "episode", "episodes"} and data.get("minutes") is not None:
            # A revision's own length instead of its plan's (D-190), or that of every new episode written now (D-192;
            # scripting.revision_minutes); refused here, before a worker starts.
            low, high = REVISION_MINUTES
            minutes = data["minutes"]
            if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or not low <= minutes <= high:
                raise AppError(t("server.start.revision_minutes", low=low, high=high), code="invalid_revision")
            payload["minutes"] = minutes
        if action == "resume":
            job = self.job(root)
            run_id = data.get("run_id") or ((job or {}).get("run") or {}).get("run_id")
            if not run_id:
                raise AppError(t("server.resume.no_run"), code="no_run")
            path = manifest_path(root, run_id)
            saved_run = read_yaml(path) if path.is_file() else {}
            if saved_run.get("kind") == "episode_audio":
                saved_inputs = read_json(path.parent / "inputs.json")
                if saved_inputs.get("audio_generation", {}).get("provider") in REMOTE_PROVIDERS:
                    remote_episode = saved_inputs["episode_id"]
                    remote_provider = saved_inputs["audio_generation"]["provider"]
            payload["run_id"] = run_id
            series = self.series_outline(root, run_id) if saved_run.get("kind") == "script" else None
            if series:
                payload["series"] = series
        if remote_episode:
            active = self.recordings()
            if (root, remote_episode) in active:
                raise AppError(t("server.audio.episode_busy"), code="episode_busy")
            limit = MAX_PARALLEL if selected_execution(root).audio == "parallel" else 1
            busy = self.worker(root) is not None
            full = len(active) >= MAX_PARALLEL or sum(where == root for where, _ in active) >= limit
            # ElevenLabs' plan counts across projects, and a resumed recording sends requests like a new one (D-188).
            plan_full = remote_provider == ELEVENLABS_PROVIDER and self.active_elevenlabs() >= MAX_ELEVENLABS_RECORDINGS
            # A held queue (D-195) keeps every new approval with the ones waiting; a resume is asked for one episode.
            held = queue_held(root)
            if not data.get("from_queue") and ((busy or full or plan_full or held) and action == "audio" or
                                               plan_full and action == "resume"):
                # It waits its turn instead of being refused (start_queued starts it when a place is free).
                return self.enqueue_audio(root, remote_episode, data)
            if busy:
                raise AppError(t("server.audio.project_busy"), code="project_busy")
            if full or plan_full:
                raise AppError(t("server.audio.capacity", count=limit), code="audio_capacity")
            with project_lock(root, shared=True):
                pass
            payload["parallel_remote"] = True
        else:
            if action in QUEUED_TEXT_ACTIONS:
                self.refuse_running(root, payload)
            if action in QUEUED_TEXT_ACTIONS and not data.get("from_queue") and (
                    any(not row.get("error") for row in read_revisions(root)) or not self.ready_to_start(root)):
                # A revision asked for while the project works, or behind waiting ones, waits its turn instead of
                # being refused (start_revisions, D-191; 2026-11-08: two revisions of Geld verstehen had to wait
                # for a three-hour run to end before they could be asked for). So do the outline's remaining
                # episodes (D-192: the same night, the rest of the season was to follow the last revision).
                return self.enqueue_revision(root, {
                    key: payload[key] for key in ("action", "episode", "message", "minutes") if key in payload})
            self.idle(root)
            # Outside the remote lane every audio job is local Qwen: a new one or a resumed one.
            gpu = action == "audio" or (action == "resume" and saved_run.get("kind") == "episode_audio")
            places = self.main_jobs()
            if len(places) >= MAX_PROJECT_JOBS:
                raise AppError(t("server.start.capacity", count=MAX_PROJECT_JOBS), code="studio_capacity")
            if gpu and any(places):
                raise AppError(t("server.start.gpu_busy"), code="gpu_busy")
            # Nobody works on this project any more, so a job still marked running lost its worker: written as stopped
            # first, it is parked or replaced like any other stopped job.
            self.settle(root)
        payload["text"] = studio_settings.text_data(root, TextChoice().model_dump())
        payload["api_key"] = self.key or None
        # The worker hands it only to Claude on the key (studio_worker.text_key, provider_pool.use_anthropic_key).
        payload["anthropic_key"] = self.anthropic_key or None
        payload["perplexity_key"] = self.perplexity_key or None
        # The worker hands it only to the search for free copies (sources.use_core_key).
        payload["core_key"] = self.core_key or None
        if action in {"audio", "resume", "check"}:
            # The Google and ElevenLabs keys reach only the steps that can speak through them.
            payload["google_key"] = self.google_key or None
            payload["elevenlabs_key"] = self.elevenlabs_key or None
        # The interface language the worker writes its texts in (D-152): the request's; without a request, as the
        # scheduler starts a resume or a queued recording, the language its job or approval was made in, else the
        # saved choice or German.
        language = studio_text.requested()
        if language is None:
            stored = (data.get("ui_language") if action == "audio" or data.get("from_queue") else
                      self.run_language(root, payload.get("run_id")) if action == "resume" else None)
            language = (stored if stored in studio_text.LANGUAGES
                        else studio_text.resolve(None, studio_text.setting(self.workspace)))
        payload["ui_language"] = language
        job = {"id": uuid.uuid4().hex, "action": action, "status": "running", "started_at": now(), "run": None,
               "ui_language": language}
        if action == "resume":
            # A resume refused before its first stage keeps showing the paused run and its decisions.
            job["run"] = saved_run or None
        if action == "resume" and type(data.get("auto_resume_count")) is int:
            job["auto_resume_count"] = data["auto_resume_count"]
        if payload.get("series"):
            # Kept with the job, so a resume that stops again still goes on with the series when it is resumed.
            job["series"] = True
        if action == "episodes" or payload.get("series"):
            # The series it writes, which „Nach dieser Folge anhalten“ names (job_outline).
            job["outline"] = payload.get("series") or payload["run_id"]
        if action == "revise":
            # What was asked for, so the same request sent twice is told from a further one (refuse_running).
            job["request"] = revision_request(payload)
        if remote_episode:
            job.update(episode=remote_episode, provider=remote_provider)
            payload["audio_job_id"] = job["id"]
        job_path = audio_job_path(root, job["id"]) if remote_episode else root / "studio/job.json"
        if not remote_episode:
            previous = read_json(root / "studio/job.json", {}) or {}
            park(root, job)
            # „Nach dieser Folge anhalten“ (D-207) goes on with a resume of the run it was asked for, else it ends.
            carry_stop_after(root, previous, job, payload)
        write_json(job_path, job)
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        errors = self.stderr_file(root, job["id"])
        try:
            # A crash before the worker's own logging starts leaves its reason in this file.
            with errors.open("wb") as stderr:
                process = subprocess.Popen([sys.executable, "-m", "podcast_automate.studio_worker", str(root)],
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=stderr,
                    text=True, encoding="utf-8", env=env, start_new_session=os.name != "nt",
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            if remote_episode:
                self.audio_processes[job["id"]] = (process, root, remote_episode)
            else:
                self.workers[root] = (process, gpu)
            record_worker(root, job["id"], process)
            process.stdin.write(json.dumps(payload, ensure_ascii=False))
            process.stdin.close()
            # Only now, whether it came from the queue or directly, does the request no longer wait: a worker that did
            # not start would have taken a paid recording's approval or a revision's feedback with it.
            if remote_episode:
                write_queue(root, [row for row in read_queue(root) if row.get("episode") != remote_episode])
            if action in QUEUED_TEXT_ACTIONS and read_revisions(root):
                started = revision_key({"episode": payload.get("episode"), "data": {"action": action}})
                write_revisions(root, [row for row in read_revisions(root) if revision_key(row) != started])
        except OSError as exc:
            reason = exc.strerror or type(exc).__name__
            message = t("server.start.worker_failed", reason=reason)
            stored_message(job, message).update(status="failed", error_code="worker_start")
            write_json(job_path, job)
            raise AppError(message, code="worker_start") from None
        return job

    def refuse_running(self, root, payload):
        """Refuse a revision identical to the one being written, and the remaining episodes while they are being
        written: a second click queued the same paid work again. Another feedback or length for the same episode still
        waits its turn, and so do the remaining episodes once the running job was asked to stop after its episode."""
        job = self.settle(root)
        if job.get("status") != "running":
            return
        if payload["action"] == "revise" and job.get("request") == revision_request(payload):
            raise AppError(t("server.start.revision_running"), code="revision_running")
        if (payload["action"] == "episodes" and job_outline(root, job) == payload["run_id"]
                and not stop_after_asked(root, job)):
            raise AppError(t("server.start.series_running"), code="revision_running")

    def stderr_file(self, root, job_id):
        """The worker's error output file. Files of finished jobs older than an hour are removed with it: their logs,
        the worker records (record_worker) and the status monitors' locks a killed monitor left behind."""
        folder = root / "studio/stderr"
        folder.mkdir(parents=True, exist_ok=True)
        keep = {job_id, (read_json(root / "studio/job.json", {}) or {}).get("id"), *self.audio_processes}
        cutoff = time.time() - 3600
        studio = root / "studio"
        leftovers = [(old, old.stem) for old in folder.glob("*.log")]
        leftovers += [(old, old.stem) for old in (studio / "workers").glob("*.json")]
        leftovers += [(old, old.name[len(".status-"):-len(".lock")]) for old in studio.glob(".status-*.lock")]
        for old, owner in leftovers:
            try:
                if owner in keep or old.stat().st_mtime >= cutoff:
                    continue
                if old.parent.name == "workers" and re.fullmatch(r"[a-f0-9]{32}", owner) and (
                        read_json(audio_job_path(root, owner), {}) or {}).get("status") == "running":
                    continue  # A recording an earlier Studio started may still run; its record identifies it.
                old.unlink()
            except OSError:
                pass  # A file another worker still holds open goes next time.
        return folder / (job_id + ".log")

    def external_worker(self, root, path):
        """The running worker of a job an earlier Studio started, verified by pid and start time, or None."""
        data = read_json(path) or {}
        identity = worker_identity(root, data) if data.get("status") == "running" else None
        if not process_alive(identity):
            return None
        try:
            return ExternalWorker(identity["pid"])
        except Exception:  # psutil: the process ended in between, or may not be inspected.
            return None

    @staticmethod
    def expect_job(root, expected):
        """A request made for one main job (``expected_job_id``) refuses another: the page's confirm dialog may stay
        open while one job ends and the next starts. Without the field the request acts on the current job."""
        if expected is None:
            return
        if expected != (read_json(root / "studio/job.json", {}) or {}).get("id"):
            raise AppError(t("server.stop.job_changed"), code="job_changed")

    def stop(self, project, job_id=None, expected_job_id=None):
        root = self.root(project)
        if job_id:
            owner = self.audio_processes.get(job_id)
            process = (owner[0] if owner[1] == root else None) if owner else \
                self.external_worker(root, audio_job_path(root, job_id))
            if owner is None and process is None:
                raise AppError(t("server.stop.audio_missing"), code="no_active_job")
        else:
            self.expect_job(root, expected_job_id)
            # A worker that outlived the Studio that started it is stopped as well, once its identity is verified.
            process = self.worker(root) or self.external_worker(root, root / "studio/job.json")
        if process is None or process.poll() is not None:
            raise AppError(t("server.stop.none"), code="no_active_job")
        stop_process_tree(process)
        return record_interruption(root, expected_job_id=job_id or expected_job_id, audio_job_id=job_id)

    def stop_after(self, project, data):
        """„Nach dieser Folge anhalten“ (D-207): the running job that writes the remaining episodes ends once the episode
        it writes now is published and read for its tags; ``enabled: false`` takes the wish back. The series looks for
        it when an episode is published, and begins nothing ahead while it stands (series_chain). The wish names the series' outline, so it outlives the
        job asked (carry_stop_after)."""
        root = self.root(project)
        if data.get("enabled", True) is False:
            # Taking the wish back is always safe, also once the job has ended or another one runs.
            (root / STOP_AFTER).unlink(missing_ok=True)
            return {"stop_after_episode": False}
        self.expect_job(root, data.get("expected_job_id"))
        job = read_json(root / "studio/job.json", {}) or {}
        if job.get("status") != "running" or not writes_series(job):
            raise AppError(t("server.stop_after.none"), code="no_active_job")
        outline = job_outline(root, job)
        write_json(root / STOP_AFTER, {"job_id": job["id"], **({"outline": outline} if outline else {}),
                                       "run_id": (job.get("run") or {}).get("run_id"), "asked_at": now()})
        return {"stop_after_episode": True}

    def stop_all(self):
        """Stop every job of this server, each one even when another's stop fails; the first failure is raised at the
        end. Whoever quits the Studio sets ``stopping`` first, or the place a stop frees is given away again."""
        failure = None
        jobs = [(root, job_id) for job_id, (_, root, _) in self.active_audio().items()]
        for root, job_id in jobs + [(root, None) for root in self.active_workers()]:
            try:
                self.stop(root.name, job_id)
            except (AppError, OSError, ValueError) as exc:
                if getattr(exc, "code", None) == "no_active_job":
                    continue  # It ended by itself in the meantime.
                logger("studio").warning("Auftrag in %s nicht angehalten (%s): %s", root.name,
                                         getattr(exc, "code", type(exc).__name__), exc)
                failure = failure or exc
        if failure is not None:
            raise failure

    def media(self, project, relative):
        root = self.root(project)
        path = inside(root, relative)
        if path.suffix.lower() != ".mp3" or not relative.startswith(("exports/", "studio/samples/")) or not path.is_file():
            raise AppError(t("server.media.missing"), code="missing_audio")
        return path


def client_scope(address, lan):
    """``local`` for this computer; ``lan`` for a device in the home network, only when the Studio was started
    for it (``pla studio --lan``); None for everything else, such as an address from the internet. The home
    network counts as this computer: the user asked for exactly that, with protection only against outside."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return None
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_loopback:
        return "local"
    return "lan" if lan and (ip.is_private or ip.is_link_local) else None


def lan_addresses():
    """This computer's addresses in the home network, the one on the default route first."""
    found = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            route.connect(("192.0.2.1", 9))  # Chooses the outgoing interface; a UDP connect sends nothing.
            found.append(route.getsockname()[0])
    except OSError:
        pass
    try:
        found += [info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    return [address for address in dict.fromkeys(found) if client_scope(address, True) == "lan"]


class StudioServer(ThreadingHTTPServer):
    """The Studio's server. On Windows SO_REUSEADDR, which Python's server sets, lets a second server bind a port in use:
    it then answered nothing and yet said it runs (review 2026-12-23). Elsewhere the option only allows a quick
    restart."""
    allow_reuse_address = os.name != "nt"
    daemon_threads = True
    # Connections that wait while the machine is busy. With Python's five, Windows refused a page's font on a loaded
    # machine (2026-12-23): one page opens up to six connections, and a phone and a second tab more.
    request_queue_size = 64


class StudioHandler(BaseHTTPRequestHandler):
    server_version = "PodcastStudio/1.0"
    # Whether this request's answer has begun: from then on an error can only end the connection.
    answering = False

    def send_response(self, *args, **kwargs):
        self.answering = True
        super().send_response(*args, **kwargs)

    def log_message(self, *_):
        pass  # No credentials, chat text or local paths in request logs.

    def send_data(self, status, body, kind="application/json; charset=utf-8", extra=None):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def guard(self, mutation=False):
        port = self.server.server_port
        scope = client_scope(self.client_address[0], self.server.studio.lan)
        if scope is None:
            raise AppError(t("server.guard.scope"), code="forbidden")
        # A device in the home network names this computer by the address it connected to. Any other name is
        # refused as before, which keeps a web page from steering the Studio through a rebound domain.
        allowed = ({f"127.0.0.1:{port}", f"localhost:{port}"} if scope == "local"
                   else {f"{self.connection.getsockname()[0]}:{port}"})
        if self.headers.get("Host") not in allowed:
            raise AppError(t("server.guard.host"), code="forbidden")
        origin = self.headers.get("Origin")
        if origin and origin not in {f"http://{h}" for h in allowed}:
            raise AppError(t("server.guard.origin"), code="forbidden")
        if self.headers.get("Sec-Fetch-Site") == "cross-site":
            raise AppError(t("server.guard.cross_site"), code="forbidden")
        if mutation and not secrets.compare_digest(self.headers.get("X-Studio-Token", ""), self.server.studio.token):
            raise AppError(t("server.guard.token"), code="forbidden")

    def drain(self):
        """Read the body a refused request already sent. On Windows, closing a socket with unread data resets
        the connection, and the browser sees an abort instead of the refusal it can act on (a stale session
        token renews itself only on the 403)."""
        remaining, self.unread = getattr(self, "unread", 0), 0
        if remaining <= 0:
            return
        previous = self.connection.gettimeout()
        try:
            # A client that sends less than it declared must not hold this thread.
            self.connection.settimeout(5)
            while remaining > 0:
                chunk = self.rfile.read(min(remaining, 65536))
                if not chunk:
                    break
                remaining -= len(chunk)
        except OSError:
            pass
        finally:
            self.connection.settimeout(previous)

    def dispatch(self, mutation=False):
        app = self.server.studio
        self.answering = False
        try:
            path = unquote(urlsplit(self.path).path)
            work = re.fullmatch(r"/api/projects/([^/]+)/work", path)
            limit = (provided_works.MAX_WORK_BYTES if work else
                     attachments.MAX_BODY_BYTES if re.fullmatch(r"/api/projects/[^/]+/upload", path) else 128000)
            length = self.headers.get("Content-Length", "0")
            # Only a body within the endpoint's limit is ever read, also to refuse it; an oversized one never is.
            self.unread = int(length) if mutation and length.isdigit() and 0 < int(length) <= limit else 0
            self.guard(mutation)
            if mutation and work:
                # A book as raw bytes, its citation in the query. Only application/octet-stream is taken: like JSON
                # it needs the browser's preflight, so no other page can post a file here.
                if self.headers.get("Content-Type", "").split(";")[0] != "application/octet-stream":
                    raise AppError(t("server.request.octet"), code="invalid_request")
                size = int(length) if length.isdigit() else 0
                if not 0 < size <= limit:
                    raise AppError(t("server.request.work_size", mb=limit // (1024 * 1024)), code="invalid_work")
                raw = self.rfile.read(size)
                self.unread = 0
                with app.mutex:
                    result = app.upload_work(work[1], raw, parse_qs(urlsplit(self.path).query))
            elif mutation:
                if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                    raise AppError(t("server.request.json"), code="invalid_request")
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= limit:
                    raise AppError(t("server.request.size"), code="invalid_request")
                raw = self.rfile.read(size)
                self.unread = 0
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise AppError(t("server.request.invalid"), code="invalid_request")
                # A conversation sample may speak through Google for some seconds, and the list of ElevenLabs voices
                # asks ElevenLabs, and the connection check asks the installed programs; none holds the Studio's lock.
                with nullcontext() if path in {"/api/pair-sample", "/api/elevenlabs/voices", "/api/check"} else app.mutex:
                    if path == "/api/quit":
                        app.stopping = True
                        try:
                            app.stop_all()
                        except BaseException:
                            app.stopping = False  # The Studio goes on, and the page says what could not be stopped.
                            raise
                        try:
                            self.send_data(200, b'{"stopped":true}')
                        finally:  # Also when the page that asked is gone already.
                            threading.Thread(target=self.server.shutdown, daemon=True).start()
                        return
                    elif path == "/api/pair-sample":
                        result = app.pair_sample(data)
                    elif path == "/api/elevenlabs/voices":
                        result = app.elevenlabs_voices()
                    elif path == "/api/check":
                        result = app.workspace_check()
                    elif path == "/api/key":
                        value, kind = data.get("key", ""), data.get("kind", "openrouter")
                        if kind not in KEY_ATTRIBUTES or not valid_key(value):
                            raise AppError(t("server.key.invalid"), code="invalid_key")
                        app.set_key(kind, value)
                        result = app.key_states()
                    elif path == "/api/projects":
                        result = app.create(data)
                    elif path == "/api/settings":
                        result = app.save_settings(data)
                    elif path == "/api/ui-language":
                        # The interface language for this workspace, outside the settings draft and its hash (D-152).
                        choice = studio_text.save_setting(app.workspace, data.get("ui_language"))
                        result = {"ui_language": choice,
                                  "language": studio_text.resolve(self.headers.get("Accept-Language"), choice)}
                    elif path == "/api/server/restart":
                        result = app.request_restart(data)
                    elif path == "/api/restore":
                        result = app.restore(data)
                    else:
                        match = re.fullmatch(r"/api/projects/([^/]+)/(save|start|stop|apply_proposal|delete|upload"
                                             r"|remove_attachment|approve|spoken_override|listening_review|jev_probe"
                                             r"|audio_queue|revision_queue|allowances|reader_state|new_version|audio_own|stop_after)", path)
                        if not match:
                            raise AppError(t("server.not_found"), code="not_found")
                        project, action = match.groups()
                        result = (app.stop(project, data.get("job_id"), data.get("expected_job_id")) if action == "stop"
                                  else getattr(app, action)(project, data))
            elif path in {"/", "/app.js", "/style.css"}:
                name = "index.html" if path == "/" else path[1:]
                body = files("podcast_automate").joinpath("web", name).read_bytes()
                self.send_data(200, body, {"index.html": "text/html", "app.js": "text/javascript", "style.css": "text/css"}[name] + "; charset=utf-8")
                return
            elif (match := re.fullmatch(r"/fonts/([a-z0-9-]+\.woff2)", path)):
                # The Studio's own fonts (IBM Plex, D-186): the page's CSP takes fonts from the Studio only.
                font = files("podcast_automate").joinpath("web", "fonts", match[1])
                if not font.is_file():
                    raise AppError(t("server.not_found"), code="not_found")
                self.send_data(200, font.read_bytes(), "font/woff2")
                return
            elif path == "/locale.js":
                # The interface language and its catalog over English (studio_text.locale_script); the answer differs
                # by Accept-Language while the choice is "auto".
                body = studio_text.locale_script(studio_text.current_language(), studio_text.setting(app.workspace))
                self.send_data(200, body.encode("utf-8"), "text/javascript; charset=utf-8", {"Vary": "Accept-Language"})
                return
            elif path == "/api/bootstrap":
                result = {**app.bootstrap(), "client": client_scope(self.client_address[0], app.lan)}
            elif path == "/api/projects":
                with app.mutex:
                    result = app.overview()
            elif path == "/api/settings":
                with app.mutex:
                    result = app.settings_view()
            elif (match := re.fullmatch(r"/api/projects/([^/]+)", path)):
                with app.mutex:
                    result = app.detail(match[1])
                result["content_version"] = content_version(result)
            elif (match := re.fullmatch(r"/api/projects/([^/]+)/status", path)):
                # The page's poll: the heavy parts are fetched again only when their fingerprint changes (D-159).
                with app.mutex:
                    data = app.detail(match[1])
                result = {**status_view(data), "content_version": content_version(data)}
            elif (match := re.fullmatch(r"/api/projects/([^/]+)/report", path)):
                result = app.production(match[1], parse_qs(urlsplit(self.path).query).get("run_id", [None])[0])
            elif (match := re.fullmatch(r"/api/projects/([^/]+)/file", path)):
                relative = parse_qs(urlsplit(self.path).query).get("path", [None])[0]
                self.send_data(200, app.diagnostic(match[1], relative).encode("utf-8"), "text/plain; charset=utf-8")
                return
            elif (match := re.fullmatch(r"/media/([^/]+)/(.*)", path)):
                self.send_audio(app.media(match[1], match[2]))
                return
            elif (match := re.fullmatch(r"/download/([^/]+)/podcast.zip", path)):
                root = app.root(match[1])
                # The Studio's own research or script worker holds the project lock for hours but never
                # writes exports; published recordings are then read without the shared lock.
                with podcast_zip(root, locked=not app.text_job_holds(root)) as (archive, filename):
                    self.send_file(archive, "application/zip", filename, allow_ranges=False)
                return
            elif (match := re.fullmatch(r"/download/([^/]+)/file/(.*)", path)):
                root = app.root(match[1])
                # The lock covers choosing and opening the recording, not sending it: a paused download would otherwise
                # keep the project busy for as long as the browser likes.
                with project_lock(root, shared=True) if not app.text_job_holds(root) else nullcontext():
                    recording = next((r for r in podcast_download(root, selected_path=match[2]).recordings if r.relative == match[2]), None)
                    if recording is None:
                        raise AppError(t("server.download.missing"), code="missing_audio")
                    opened = recording.path.open("rb")
                with opened:
                    self.send_stream(opened, "audio/mpeg", recording.filename)
                return
            elif (match := re.fullmatch(r"/download/([^/]+)/kit/([^/]+)", path)):
                # One text file of the podcast's kit, the transcript above all, without the MP3s of the ZIP: only the
                # files the ZIP carries and only while the kit covers the published episodes, as the ZIP has it.
                root = app.root(match[1])
                with project_lock(root, shared=True) if not app.text_job_holds(root) else nullcontext():
                    if match[2] not in PODCAST_FILES or saved_podcast_kit(root) is None:
                        raise AppError(t("server.kit.missing"), code="missing_kit")
                    source = inside(root, f"{PODCAST_FOLDER}/{match[2]}")
                    kind = "text/markdown" if source.suffix == ".md" else "text/plain"
                    name, opened = f"{name_part(load_project(root).topic, 44)} - {match[2]}", source.open("rb")
                with opened:
                    self.send_stream(opened, f"{kind}; charset=utf-8", name)
                return
            elif (match := re.fullmatch(r"/samples/(de-DE|en-US)/([a-z_]+)", path)):
                if match[2] not in {v.lower() for v in VOICES}:
                    raise AppError(t("server.sample.voice_missing"), code="not_found")
                audio = inside(app.projects, f"voice-samples/{match[1]}/{match[2]}/audio.mp3")
                self.send_audio(audio)
                return
            elif (match := re.fullmatch(r"/samples/gemini/(de-DE|en-US)/([A-Za-z]+)", path)):
                audio = ready_sample(app.projects, match[2], match[1])
                if audio is None:
                    raise AppError(t("server.sample.missing"), code="not_found")
                self.send_audio(audio)
                return
            elif (match := re.fullmatch(r"/samples/google/(de-DE|en-US)/([0-9a-f]{64})", path)):
                audio = ready_pair_file(app.projects, match[1], match[2])
                if audio is None:
                    raise AppError(t("server.pair.missing"), code="not_found")
                self.send_audio(audio)
                return
            else:
                raise AppError(t("server.not_found"), code="not_found")
            self.send_data(200, json.dumps(result, ensure_ascii=False).encode("utf-8"))
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return  # A cancelled download still exits its context and cleans up.
        except Exception as exc:  # noqa: BLE001  (every request gets an answer, and only one)
            self.failed(app, exc)

    def failed(self, app, exc):
        """Answer a request that raised: a refusal, or for the unexpected a plain error."""
        if self.answering:
            # The answer is under way, for a download perhaps half of it: a refusal would land inside the file.
            logger("studio").warning("Antwort auf %s abgebrochen: %s", urlsplit(self.path).path, type(exc).__name__,
                                     exc_info=None if isinstance(exc, TimeoutError) else exc)
            self.close_connection = True
        elif isinstance(exc, (AppError, ValueError, KeyError, TypeError, OSError)):
            if not isinstance(exc, AppError):
                # Request bodies and paths stay out of the log; the traceback names the failing code.
                logger("studio").warning("Anfrage %s abgewiesen: %s", urlsplit(self.path).path, type(exc).__name__, exc_info=exc)
            self.refuse(app, exc)
        else:
            # Review 2026-11-14: a stop whose worker outlived taskkill's ten seconds raised TimeoutExpired, and the page
            # saw only a dropped connection.
            logger("studio").error("Anfrage %s fehlgeschlagen: %s", urlsplit(self.path).path, type(exc).__name__, exc_info=exc)
            self.refuse(app, AppError(t("server.request.unexpected"), code="processing_failed"), status=500)

    def refuse(self, app, exc, status=None):
        """The error answer: the code, the message without the stored keys and with local paths cut to file names
        (review 2026-11-14: a pipeline message such as „Datei nicht lesbar: C:\\Users\\…“ reached the page, in LAN mode
        too), and the message's language."""
        code = exc.code if isinstance(exc, AppError) else "invalid_request"
        raw = (exc.args[0] if exc.args else "") if isinstance(exc, AppError) else t("server.request.failed")
        message, language = str(raw), message_language(raw)
        for key in app.stored_keys():
            message = message.replace(key, t("server.key_hidden"))
        message = paths_only(message) or message
        self.drain()
        status = status or {"forbidden": 403, "not_found": 404, "job_changed": 409, "revision_running": 409}.get(code, 400)
        self.send_data(status, json.dumps({"error": message, "code": code, "message_language": language},
                                          ensure_ascii=False).encode("utf-8"))

    def send_audio(self, path):
        self.send_file(path, "audio/mpeg")

    def send_file(self, path, kind, filename=None, *, allow_ranges=True):
        with path.open("rb") as source:
            self.send_stream(source, kind, filename, allow_ranges=allow_ranges)

    def send_stream(self, source, kind, filename=None, *, allow_ranges=True):
        """Send an open file, or the part of it a Range header asks for."""
        size = os.fstat(source.fileno()).st_size
        start, end, status = 0, size - 1, 200
        headers = {"Accept-Ranges": "bytes" if allow_ranges else "none"}
        if filename:
            headers["Content-Disposition"] = disposition(filename)
        requested = self.headers.get("Range") if allow_ranges else None
        if requested:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", requested)
            # "bytes=-N" asks for the last N bytes, where some players look for an MP3's tags.
            last = int(match[2]) if match and not match[1] and match[2] else 0
            if not match or (int(match[1]) >= size if match[1] else not last or not size):
                self.send_data(416, b"", extra={"Content-Range": f"bytes */{size}"})
                return
            start, end = (max(0, size - last), end) if not match[1] else (
                int(match[1]), min(int(match[2]) if match[2] else end, end))
            if end < start:
                self.send_data(416, b"")
                return
            status = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        self.send_response(status)
        for key, value in {"Content-Type": kind, "Content-Length": str(end - start + 1),
                           "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", **headers}.items():
            self.send_header(key, value)
        self.end_headers()
        if filename:
            self.connection.settimeout(STALLED_DOWNLOAD_SECONDS)
        source.seek(start)
        remaining = end - start + 1
        while remaining:
            chunk = source.read(min(65536, remaining))
            if not chunk:
                break
            self.wfile.write(chunk)
            remaining -= len(chunk)

    def ui_language(self):
        """The interface language this request is answered in (D-152)."""
        return studio_text.resolve(self.headers.get("Accept-Language"), studio_text.setting(self.server.studio.workspace))

    def do_GET(self):
        with studio_text.using(self.ui_language()):
            self.dispatch()

    def do_POST(self):
        with studio_text.using(self.ui_language()):
            self.dispatch(True)


def make_server(workspace, port=8765, *, lan=False, vault=None):
    """``lan`` listens on every interface, so devices in the home network reach the Studio (client_scope). ``vault``
    keeps the keys across restarts (key_store.Vault, D-167); only ``serve`` passes one."""
    server = StudioServer(("0.0.0.0" if lan else "127.0.0.1", port), StudioHandler)
    server.studio = Studio(Path(workspace), vault=vault)
    server.studio.load_stored_keys()
    server.studio.lan, server.studio.port = lan, server.server_port
    return server


def port_in_use(port, detail="another program"):
    return AppError(f"Port {port} is already in use by {detail}. Close it, or start this Studio on another port, for "
                    f"example with --port {port + 1}.", code="port_in_use", status="blocked")


def bound_server(workspace, port, **options):
    """make_server once the port is free. The one this server replaces may need a moment to give it back (relaunch);
    a port that stays taken is said plainly instead of ending in a traceback."""
    deadline = time.monotonic() + PORT_WAIT_SECONDS
    while True:
        try:
            return make_server(workspace, port, **options)
        except OSError as exc:
            if exc.errno not in {errno.EADDRINUSE, errno.EACCES}:
                raise
            if time.monotonic() >= deadline:
                raise port_in_use(port) from exc
            time.sleep(0.25)


def serve(workspace, port=8765, open_browser=True, *, lan=False):
    url = f"http://127.0.0.1:{port}"
    # A second double-click reopens this workspace instead of starting another server.
    try:
        with urlopen(url + "/api/bootstrap", timeout=2) as response:
            existing = json.load(response)
        if isinstance(existing, dict) and existing.get("app") == "podcast-studio" and existing.get("workspace") == str(Path(workspace).resolve()):
            if lan and not (existing.get("lan") or {}).get("enabled"):
                print("Podcast Studio is already running, but only on this computer. Click \"Quit Studio\" in the Studio "
                      "once no job is running, then open the home-network launcher again.", flush=True)
                return
            if open_browser:
                webbrowser.open(url)
            print(f"Podcast Studio is already running: {url}", flush=True)
            return
        if isinstance(existing, dict) and existing.get("app") == "podcast-studio":
            # Until 2026-12-23 a Studio of another folder started beside it on Windows, said it runs, and its browser
            # window showed the other one's projects.
            raise port_in_use(port, f"the Podcast Studio of {existing.get('workspace')}")
    except (OSError, ValueError):
        pass
    with project_lock(Path(workspace) / ".studio"):
        configure_logging(Path(workspace) / ".studio/studio.log")
        studio_text.remember_auto(workspace)
        server = bound_server(workspace, port, lan=lan, vault=Vault())
        # Called from the scheduler once nothing runs; shutdown returns serve_forever below.
        server.studio.restart_hook = server.shutdown
        server.studio.start_scheduler()
        url = f"http://127.0.0.1:{server.server_port}"
        logger("studio").info("Studio gestartet: %s%s", url, " (auch im Heimnetz)" if lan else "")
        print(f"Podcast Studio: {url}\nKeep this window open. Quit with Ctrl+C.", flush=True)
        if lan:
            addresses = [f"http://{address}:{server.server_port}" for address in lan_addresses()]
            print("In your home network, for example from a phone: " + (" or ".join(addresses) if addresses else
                  "no home-network address found; \"ipconfig\" shows it as the IPv4 address"), flush=True)
        if open_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        finally:
            app = server.studio
            with app.mutex:
                app.stopping = True
                try:
                    app.stop_all()
                except (AppError, OSError, ValueError):
                    pass  # Logged there; the server closes in any case.
            server.server_close()
    if server.studio.restarting:
        # The port and the workspace lock are free again; the new server takes both.
        relaunch(workspace, server.server_port, lan)
        print("Podcast Studio is restarting with the new code in the background. You can close this window.",
              flush=True)
