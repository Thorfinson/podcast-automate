"""One Studio job per process; secrets arrive through stdin, never command arguments."""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
from datetime import datetime, timezone
from pathlib import Path

from .prompts import instructions
from .codex import CodexAdapter  # noqa: F401  (tests patch podcast_automate.studio_worker.CodexAdapter.structured)
from . import attachments, studio_settings, studio_text
from .doctor import inspect
from .episode_audio import run_episode_audio, saved_expression, tag_episode
from .expression import TAG
from .errors import AppError
from .execution import selected_execution
from .editorial import terminology
from .logs import add_secret, configure_logging, logger, record_failure
from .models import now
from .provider_pool import AdapterPool, text_generation_settings, text_key as pool_key, use_anthropic_key, use_worker_key
from .research import reserve_call, run_research, latest_research_run, settle_call
from .run_budget import run_text_generation
from .runner import manifest_path, run_observer
from .script_artifacts import late_input
from .scripting import (approve_outline, next_episode, outline_episodes, outline_hash, run_script,
                        run_series_review)
from .series_chain import SeriesChain, keeps, recorded_runs
from .teaching_research import gaps_in
from .elevenlabs_speech import ElevenLabsSpeech
from .google_speech import GoogleSpeech
from .publish_kit import build_podcast_kit, build_publish_kit
from .sources import use_core_key, use_unpaywall_email
from .speech import GeminiSpeech, selected_audio
from .storage import digest, file_hash, load_project, project_lock, read_yaml, write_json
from .subscriptions import quota_retry_at
from .studio import STOP_AFTER, BriefProposal, TextChoice, audio_job_path, chat_limits, read_json, stop_after_asked
from .studio_progress import safe_script_progress, watch
from .status_summary import UI_LANGUAGES, interface_language, start_monitor
from .process import stop_process_tree
from .voice_samples import generate_sample, generate_samples

# What the chat partner calls the settings page in each interface language (D-152); the prompt names no label itself.
# Must match the page's navigation label in web/app.js.
SETTINGS_PAGE = {"de": "Einstellungen", "en": "Settings"}


def tag_episodes(root, episodes, api_key=None, *, run_id=None, progress=None):
    """Inline audio tags for several published episodes at once (episode_audio.tag_episode). One that fails is
    reported with its reason and does not stop the others; only when every one fails does the first reason stop.

    ``studio/expression/progress.json`` says while it runs how many are done, so the Studio can show when the
    tags are placed, also at the end of a script run (``run_id``); ``progress`` also receives the counts."""
    results, failures = {}, []
    state = {"status": "running", "run_id": run_id, "done": 0, "total": len(episodes), "started_at": now()}
    report = root / "studio" / "expression" / "progress.json"

    def publish():
        write_json(report, {**state, "updated_at": now()})
        if progress:
            progress({"phase": "expression", "completed_segments": state["done"], "total_segments": state["total"]})
    publish()
    try:
        with ThreadPoolExecutor(max_workers=max(1, min(5, len(episodes))), thread_name_prefix="expression") as pool:
            futures = {pool.submit(copy_context().run, tag_episode, root, episode, api_key=api_key): episode
                       for episode in episodes}
            for future in as_completed(futures):
                episode = futures[future]
                try:
                    record = future.result()
                    results[episode] = {"tags": sum(len(TAG.findall(text)) for text in record["segments"].values()),
                                        "rejected": record.get("rejected", "")}
                except AppError as exc:
                    failures.append(exc)
                    results[episode] = {"error": str(exc), "code": exc.code}
                state["done"] += 1
                publish()
    finally:
        state["status"] = "completed" if len(failures) < len(episodes) or not episodes else "stopped"
        publish()
    if episodes and len(failures) == len(episodes):
        raise failures[0]
    return {episode: results[episode] for episode in episodes}


def publish_kits(root, episodes, api_key=None, *, fresh=False, progress=None):
    """The companion kits of several published episodes, one after another (publish_kit.build_publish_kit, one model
    call each unless its descriptions are saved). One that fails is reported with its reason and does not stop the
    others; only when every one fails does the first reason stop."""
    results, failures = {}, []
    for done, episode in enumerate(episodes):
        if progress:
            progress({"phase": "publish_kit", "completed_segments": done, "total_segments": len(episodes),
                      "current_episode": episode})
        try:
            kit = build_publish_kit(root, episode, api_key=api_key, fresh=fresh)
            results[episode] = {"folder": kit["folder"], "characters": kit["description"]["characters"],
                                "sources": kit["description"]["sources_total"], "reused": kit["descriptions_reused"]}
        except AppError as exc:
            failures.append(exc)
            results[episode] = {"error": str(exc), "code": exc.code}
    if progress:
        progress({"phase": "publish_kit", "completed_segments": len(episodes), "total_segments": len(episodes)})
    if episodes and len(failures) == len(episodes):
        raise failures[0]
    return results


def express_published(root, run, api_key=None):
    """After a script run finished, place the tags of the episodes it published, when the project records with
    Gemini and its expression layer; the reader then sees them before approving audio. A failure here never
    undoes the finished run: the reading page offers "Ausdruck setzen" for any episode still without tags."""
    if run.kind != "script" or run.status != "completed":
        return None
    audio = selected_audio(root, load_project(root))
    if not (audio.remote and audio.expression):
        return None
    missing = []
    for folder in sorted((root / "episodes").glob("ep_*")):
        pointer = read_json(folder / "latest.json", {})
        script = folder / "script.yaml"
        if (pointer.get("run_id") == run.run_id and script.is_file()
                and saved_expression(root, folder.name, file_hash(script),
                                     backchannels=audio.provider == "google_gemini_tts") is None):
            missing.append(folder.name)
    try:
        return tag_episodes(root, missing, api_key, run_id=run.run_id) if missing else None
    except AppError as exc:
        logger("worker").warning("Ausdruck nach dem Skriptlauf nicht gesetzt (%s); auf der Leseseite erneut anstoßen.",
                                 exc.code)
        return None


def probe_key(root, request, run_id=None):
    """The Studio's OpenRouter key reaches a script run only when that run asked for the Jev gap probe."""
    execution = (read_json(manifest_path(root, run_id).parent / "script_request.json", {}).get("execution") if run_id
                 else selected_execution(root).model_dump()) or {}
    return request.get("api_key") if execution.get("jev_probe") else None


def text_key(root, request, run_id):
    """The key goes to a text run only while the run works with a provider that bills it, as started or as switched:
    OpenRouter's key to OpenRouter, the Anthropic key to Claude on the key (D-145)."""
    current = run_text_generation(manifest_path(root, run_id).parent) or {}
    return pool_key(current, request.get("api_key"), request.get("anthropic_key"))


def connection_checks(runtime, audio, keys):
    """The connection check of a project (action ``check``) or of a workspace without one (Studio.workspace_check):
    the doctor's, and the key the audio route needs. ``keys`` holds the Studio's keys and ``ui_language`` as a job
    request does."""
    checks = inspect(runtime, include_tts=not audio.remote, anthropic_key=keys.get("anthropic_key"),
                     perplexity_key=keys.get("perplexity_key"), openrouter_key=keys.get("api_key"))
    if audio.remote:
        google, eleven = audio.provider == "google_gemini_tts", audio.provider == "elevenlabs_tts"
        engine = (GoogleSpeech(keys.get("google_key")) if google
                  else ElevenLabsSpeech(keys.get("elevenlabs_key")) if eleven
                  else GeminiSpeech(keys.get("api_key")))
        try:
            engine.require_key()
            available = True
        except AppError:
            available = False
        name = "Google-Key" if google else "ElevenLabs-Key" if eleven else "Gemini-TTS-Key"
        # In the interface language the check was started in (D-152); until 2026-11-14 always German.
        detail = ("server.check.key_present" if available else "server.check.google_missing" if google
                  else "server.check.elevenlabs_missing" if eleven else "server.check.openrouter_missing")
        checks["checks"].append({"name": name, "ok": available, "detail": str(studio_text.text(
            interface_language(keys.get("ui_language")), detail))})
        checks["ready"] = checks["ready"] and available
    return checks


def perform(root, request, sample_progress=None):
    action = request["action"]
    config = load_project(root)
    choice = TextChoice.model_validate(request["text"])
    kwargs = choice.kwargs()
    kwargs["api_key"] = pool_key({"provider": choice.provider}, request.get("api_key"), request.get("anthropic_key"))
    saved_key = text_key(root, request, request["run_id"]) if action == "replan" else None
    # New research and script runs bind the workspace's web search (D-151); resumed ones keep theirs. The model's own
    # search is the default and passes nothing, so such calls stay as they were.
    web_search = studio_settings.web_search(root)
    search = {"web_search": web_search} if web_search != "model" else {}
    if action == "check":
        return {"checks": connection_checks(config.runtime, selected_audio(root, config), request)}
    if action == "audio_sample":
        return {"sample": generate_sample(root, request["voice"], request["language"], request.get("api_key"))}
    if action == "audio_samples":
        return {"samples": generate_samples(root, request["language"], request.get("api_key"), sample_progress)}
    if action == "assistant":
        with project_lock(root):
            conversation = read_json(root / "studio/chat.json", [])
            user_message = {"role": "user", "message": request["message"]}
            if conversation and conversation[-1] == user_message:
                # Sending an unanswered message again replaces it instead of repeating it.
                conversation = conversation[:-1]
            write_json(root / "studio/chat.json", [*conversation, user_message])
            selection = text_generation_settings(config, **{key: value for key, value in kwargs.items() if key != "api_key"})
            adapter = AdapterPool(config.runtime, selection, api_key=kwargs["api_key"])
            adapter.require_key()
            work = root / "studio/assistant"
            number = reserve_call(work, chat_limits(root, config.research_limits), billed=adapter.billed())
            # The interface language the request was sent in (D-152): the partner answers in it when the user's own
            # language is unclear, and names the settings page as the page does.
            language = interface_language(request.get("ui_language"))
            # The machine-learning names only for a machine-learning brief; no receipt binds this prompt's text.
            prompt = (
                terminology(config.language, config.topic, config.central_question) +
                instructions("studio_assistant") + " " +
                attachments.MATERIAL_RULES +
                instructions("studio_assistant_attachments") + "\n" +
                json.dumps({"brief": {**{key: getattr(config, key) for key in
                    ("topic", "central_question", "prior_knowledge", "depth_request", "focus_questions", "excluded_topics",
                     "language", "target_total_minutes", "seed_urls", "series_goal", "recency_months")},
                    # A trial project (D-157) keeps its topic narrow; other briefs show no such key.
                    **({"trial": True} if config.trial else {})},
                    "studio": {"language": UI_LANGUAGES[language], "settings_page": SETTINGS_PAGE[language]},
                    # What the settings page holds, for answers about it; the conversation does not change it.
                    "saved_settings": {"text": choice.normalized(), "audio_settings": selected_audio(root, config).model_dump(),
                                       "execution": selected_execution(root).model_dump()},
                    "attachments": attachments.context(root),
                    "conversation": conversation[-16:], "user_message": request["message"]}, ensure_ascii=False))
            try:
                proposal, _ = adapter.structured(prompt, BriefProposal, work / f"call_{number:03d}",
                                                  prompt_version="studio_brief.v9-added-questions", search=False)
            finally:
                settle_call(work, number, work / f"call_{number:03d}")
            # Text model, audio and execution are the settings page's for every project (studio_settings, 2026-10-03):
            # a proposal carries the brief only, whatever the model put there.
            proposal.text = proposal.audio_settings = proposal.execution = None
            conversation.extend([user_message,
                                 {"role": "assistant", **proposal.model_dump()}])
            write_json(root / "studio/chat.json", conversation)
            write_json(root / "studio/proposal_inputs.json", {"proposal_hash": digest(conversation[-1]),
                       "attachments_hash": digest(attachments.inventory(root))})
            return {"proposal": proposal.model_dump()}
    if action == "research":
        if choice.provider == "codex_cli":
            research_choice = {key: kwargs[key] for key in ("model", "reasoning_effort")}
        elif choice.provider in {"claude_code", "auto"}:
            research_choice = {"backend": choice.provider, "model": kwargs["model"], "reasoning_effort": kwargs["reasoning_effort"]}
        elif choice.provider == "claude_api":
            # Claude on the key searches with its own web tools and bills the key (D-145).
            research_choice = {"backend": "claude_api", "model": kwargs["model"],
                               "reasoning_effort": kwargs["reasoning_effort"], "api_key": kwargs["api_key"]}
        elif web_search == "perplexity":
            # OpenRouter has no web tools; with Perplexity it researches on its own (D-151).
            research_choice = {"backend": "openrouter", "model": kwargs["model"],
                               "reasoning_effort": kwargs["reasoning_effort"], "api_key": kwargs["api_key"]}
        else:
            # OpenRouter has no web tools; research runs on the subscriptions with the automatic rule.
            research_choice = {"backend": "auto"}
        # Studio runs always stop for the plan projection; the approval comes from the research page.
        # The earlier research's stored sources as a starting library, when the page asked for it.
        seed = {"seed_corpus": latest_research_run(root)} if request.get("seed_corpus") else {}
        if request.get("extend"):
            # Only the focus questions added since that finished run, beside its answers (research_extension).
            seed = {"extend": request["extend"]}
        run = run_research(root, **research_choice, plan_review="required", **search, **seed)
    elif action == "plan":
        run = run_script(root, plan_only=True, probe_key=probe_key(root, request), **search, **kwargs)
    elif action == "replan":
        run = run_script(root, plan_only=True, resume=True, run_id=request["run_id"],
                         outline_feedback=request["message"], api_key=saved_key,
                         probe_key=probe_key(root, request, request["run_id"]))
    elif action in {"script", "episode", "episodes"}:
        # A series is written in order, one run per episode, each reading what the earlier ones said (D-184): the
        # outline's approval writes its first episode, "episode" the next or the one named, "episodes" every remaining
        # one after the other, stopping where one stops. Once all are written, the series review reads them together.
        outline = request["run_id"]
        if action == "script":
            approve_outline(root, outline, request["plan_hash"])
        return write_in_order(root, outline, request, search, kwargs, chain=action == "episodes",
                              episode=request.get("episode") if action == "episode" else None)
    elif action == "series_review":
        review = run_series_review(root, outline_run=request["run_id"],
                                   **{key: kwargs[key] for key in ("backend", "model", "reasoning_effort") if key in kwargs})
        return {"run": review.model_dump(mode="json")}
    elif action == "revise":
        run = run_script(root, revise=request["episode"], feedback=request["message"], minutes=request.get("minutes"),
                         probe_key=probe_key(root, request), **search, **kwargs)
    elif action == "expression":
        episodes = request.get("episodes") or sorted(folder.name for folder in (root / "episodes").glob("ep_*")
                                                     if (folder / "script.yaml").is_file())
        return {"expression": tag_episodes(root, episodes, request.get("api_key"), progress=sample_progress)}
    elif action == "publish_kit" and request.get("podcast") is True:
        # The whole podcast's kit with the transcript of every episode (publish_kit.build_podcast_kit), one model call
        # unless its descriptions are saved.
        kit = build_podcast_kit(root, api_key=request.get("api_key"), fresh=request.get("fresh") is True)
        return {"podcast_kit": {"folder": kit["folder"], **kit["transcript"], "sources": len(kit["sources"]),
                                "characters": kit["description"]["characters"], "reused": kit["descriptions_reused"]}}
    elif action == "publish_kit":
        episodes = request.get("episodes") or sorted(folder.name for folder in (root / "episodes").glob("ep_*")
                                                     if (folder / "script.yaml").is_file())
        return {"publish_kit": publish_kits(root, episodes, request.get("api_key"), fresh=request.get("fresh") is True,
                                            progress=sample_progress)}
    elif action == "audio":
        rerender = request.get("rerender") is True
        run = run_episode_audio(root, episode=request["episode"], approve_audio=not rerender,
            approval_note=("Neu gerendert mit der gespeicherten Freigabe; nur Sprechformen geändert." if rerender
                           else "Skript in Podcast Studio gelesen und ausdrücklich für Audio freigegeben."),
            expected_script_hash=request["script_hash"], expected_readable_hash=request["readable_hash"],
            expected_config_hash=request["config_hash"], audio_choice=request.get("audio_settings"),
            expected_audio_hash=request.get("audio_hash"), api_key=request.get("api_key"),
            parallel_remote=request.get("parallel_remote", False), expected_expression_hash=request.get("expression_hash"),
            speech_key=request.get("google_key"), elevenlabs_key=request.get("elevenlabs_key"),
            expected_music_hash=request.get("music_hash"), keep_recorded_tags=request.get("montage_only") is True)
    elif action == "resume":
        run_id = request["run_id"]
        path = manifest_path(root, run_id)
        manifest = read_yaml(path)
        if manifest["kind"] == "script":
            saved = read_json(path.parent / "script_request.json", {})
            # An interrupted outline remains an outline; resume is never an approval.
            approval = read_json(path.parent / "plan_approval.json", {})
            plan_only = saved.get("require_plan_approval", False) and (
                manifest["stages"]["planning"]["status"] != "completed" or not approval or
                approval.get("plan_hash") != outline_hash(path.parent))
            if saved.get("require_plan_approval") and not saved.get("episode") and not plan_only:
                # An approved outline writes its episodes one run each, in order (D-184): resuming it writes the next
                # one instead of every episode at once. 2026-11-01: Asimov v2's and Orlagau v2's series runs waited so.
                episode = next_episode(root, run_id)
                if episode is None:
                    raise AppError("Alle Folgen dieses Inhaltsverzeichnisses sind geschrieben.", code="series_written",
                                   status="blocked")
                run = run_script(root, episode=episode, outline_run=run_id, probe_key=probe_key(root, request),
                                 **search, **kwargs)
            elif request.get("series") and not plan_only:
                # An episode run of "episodes" that stopped: its resume goes on with the remaining episodes as the
                # stopped job would have (Studio.series_outline names the outline), at the length it was given.
                return write_in_order(root, request["series"],
                                      {**request, "minutes": late_input(path.parent, "episode_minutes")}, search,
                                      kwargs, chain=True, resumed=run_id)
            else:
                run = run_script(root, resume=True, run_id=run_id, plan_only=plan_only,
                                 api_key=text_key(root, request, run_id), probe_key=probe_key(root, request, run_id))
        elif manifest["kind"] == "research":
            # Also for the scheduler's automatic resume after a quota reset: the gate is never bypassed.
            run = run_research(root, resume=True, run_id=run_id, plan_review="required",
                               api_key=text_key(root, request, run_id))
        elif manifest["kind"] == "episode_audio":
            run = run_episode_audio(root, resume=True, run_id=run_id, api_key=request.get("api_key"),
                                    parallel_remote=request.get("parallel_remote", False),
                                    speech_key=request.get("google_key"), elevenlabs_key=request.get("elevenlabs_key"))
        else:
            raise AppError("Diesen älteren Probentyp über die vorhandenen Werkzeuge fortsetzen.", code="unsupported_run")
    else:
        raise AppError("Unbekannter Auftrag.", code="invalid_action")
    if action in {"revise", "resume"}:
        express_published(root, run, request.get("api_key"))
    return {"run": run.model_dump(mode="json")}


def write_in_order(root, outline, request, search, kwargs, *, chain, episode=None, resumed=None) -> dict:
    """Write the outline's episodes one run each (D-184): ``episode`` or the next unwritten one, with ``chain`` every
    remaining one, overlapping, stopping where one stops (write_series, D-293); ``resumed`` is the run of the series
    the user resumes. The request's ``minutes`` give every episode it writes that length instead of the outline's
    (D-192). Once all are written, the series review reads them together. Asked to stop after the current episode
    (D-207), the chain ends once that one is published and read for its tags."""
    run, stopped = None, False
    if chain:
        run, stopped = write_series(root, outline, request, search, kwargs, resumed)
        if stopped:
            (root / STOP_AFTER).unlink(missing_ok=True)
    elif episode := episode or next_episode(root, outline):
        run = run_script(root, episode=episode, outline_run=outline, probe_key=probe_key(root, request),
                         minutes=request.get("minutes"), **search, **kwargs)
        express_published(root, run, request.get("api_key"))
    if run is None:
        raise AppError("Alle Folgen dieses Inhaltsverzeichnisses sind geschrieben.", code="series_written",
                       status="blocked")
    result = {"run": run.model_dump(mode="json")}
    if stopped:
        # The job ends as done; „Alle restlichen“ goes on with this episode later.
        result.update(stopped_after_episode=True, next_episode=next_episode(root, outline))
    if run.status == "completed" and next_episode(root, outline) is None:
        result["series_review"] = series_review_after(root, outline, kwargs)
    return result


def write_series(root, outline, request, search, kwargs, resumed=None):
    """Every episode of the outline not written yet (series_chain.SeriesChain). A run an earlier job of the series began
    ahead goes on; an episode whose run stopped with an error of its own is resumed with the series, and starts over
    when the series is started anew. Returns what SeriesChain.run returns."""
    minutes, again, run = request.get("minutes"), None, None
    known = recorded_runs(root, outline)

    def resume(run_id, **place):
        return run_script(root, resume=True, run_id=run_id, api_key=text_key(root, request, run_id),
                          probe_key=probe_key(root, request, run_id), **place)

    def unwritten():
        return [row["episode_id"] for row in outline_episodes(root, outline) if row["run_id"] is None]
    if resumed:
        again = read_json(manifest_path(root, resumed).parent / "script_request.json", {}).get("episode")
        if again in unwritten():
            known[again] = resumed
        else:
            # It ended while it published its episode: that is finished first, then the rest follows.
            run = resume(resumed)
            express_published(root, run, request.get("api_key"))
            asked = run.status == "completed" and stop_after_asked(root, outline=outline)
            if run.status != "completed" or asked:
                return run, asked
            again = None
    choice = None if resumed else text_generation_settings(
        load_project(root), **{key: value for key, value in kwargs.items() if key != "api_key"}, **search)

    def write(episode, run_id, place):
        if run_id is not None:
            return resume(run_id, place=place)
        return run_script(root, episode=episode, outline_run=outline, probe_key=probe_key(root, request),
                          minutes=minutes, place=place, **search, **kwargs)
    chain = SeriesChain(root, outline, unwritten(), write=write, known=known, resumed=again,
                        finished=lambda done: express_published(root, done, request.get("api_key")),
                        stop_asked=lambda: stop_after_asked(root, outline=outline),
                        reusable=keeps(root, minutes=minutes, choice=choice, renew_stopped=not resumed))
    last, stopped = chain.run()
    return last or run, stopped


def series_review_after(root, outline, kwargs) -> dict:
    """The series review once the outline's last episode is published, recorded with the job; a review that stops
    (quota, budget) leaves the job's episode published, and the outline page offers the review again."""
    try:
        review = run_series_review(root, outline_run=outline,
                                   **{key: kwargs[key] for key in ("backend", "model", "reasoning_effort") if key in kwargs})
    except AppError as exc:
        return {"status": "blocked", "code": exc.code, "message": str(exc)}
    return {"run_id": review.run_id, "status": review.status}


# SetThreadExecutionState flags: keep the system running while this thread asks, until it asks no more.
ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001


def keep_awake():
    """Keep the computer from going to sleep while this worker runs; returns the call that allows sleep again.

    2026-10-02: the PC slept from 23:14 to 09:30 during runs, and a quota reset at 01:20 went unused. On Windows
    the worker's main thread asks for the system to stay on (the display may still turn off); on macOS
    ``caffeinate`` holds it for this process's lifetime. Elsewhere, under ``CI`` and with ``PLA_KEEP_AWAKE=0``
    (tests that start real workers) nothing happens."""
    if os.environ.get("PLA_KEEP_AWAKE") == "0" or os.environ.get("CI"):
        return lambda: None
    if os.name == "nt":
        try:
            import ctypes
            kernel = ctypes.WinDLL("kernel32")
            kernel.SetThreadExecutionState.argtypes = [ctypes.c_uint32]
            kernel.SetThreadExecutionState.restype = ctypes.c_uint32
            if kernel.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED):
                return lambda: kernel.SetThreadExecutionState(ES_CONTINUOUS)
        except (OSError, AttributeError):
            pass
        return lambda: None
    if platform.system() == "Darwin" and shutil.which("caffeinate"):
        try:
            holder = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return holder.terminate
        except OSError:
            pass
    return lambda: None


def process_started_at() -> str:
    """When this worker process was created, so a restarted Studio can tell its worker from a reused process id."""
    try:
        import psutil
        return datetime.fromtimestamp(psutil.Process(os.getpid()).create_time(), timezone.utc).isoformat()
    except Exception:  # noqa: BLE001  (an optional fact; the job starts without it)
        return now()


def answered_calls(root, run_id):
    """How many calls of the run have an answer (``calls/call_NNN/response.json``), or None without a readable run."""
    if not isinstance(run_id, str):
        return None
    try:
        calls = manifest_path(root, run_id).parent / "calls"
        return sum(1 for _ in calls.glob("call_*/response.json")) if calls.is_dir() else 0
    except (AppError, OSError, TypeError):
        return None


def main():
    root = Path(sys.argv[1]).resolve()
    request = json.loads(sys.stdin.read())
    add_secret(request.get("api_key"))
    add_secret(request.get("google_key"))
    add_secret(request.get("elevenlabs_key"))
    add_secret(request.get("anthropic_key"))
    use_anthropic_key(request.get("anthropic_key"))
    add_secret(request.get("perplexity_key"))
    use_worker_key("perplexity", request.get("perplexity_key"))
    add_secret(request.get("core_key"))
    use_core_key(request.get("core_key"))
    # Not a secret: the workspace setting, read where the worker starts, so every source import of its job sees it.
    use_unpaywall_email(studio_settings.unpaywall_email(root))
    configure_logging(root / "studio/worker.log")
    job_path = audio_job_path(root, request["audio_job_id"]) if request.get("audio_job_id") else root / "studio/job.json"
    job = read_json(job_path)
    # An automatic resume (the scheduler's count) that gets answers made progress: the count starts again, so
    # studio.MAX_AUTO_RESUMES bounds resumes without progress, not the quota pauses of a long run (D-155).
    answered = (answered_calls(root, request.get("run_id"))
                if request.get("action") == "resume" and job.get("auto_resume_count") else None)

    def progressed():
        if answered is not None and (answered_calls(root, request.get("run_id")) or 0) > answered:
            job["auto_resume_count"] = 0
    logger("worker").info("Auftrag %s gestartet (%s)", job.get("id"), request.get("action"))
    # The worker names itself in its job file, so a restarted Studio finds it again (pid plus creation time).
    job.update(pid=os.getpid(), started_process_at=process_started_at())
    write_json(job_path, job)
    allow_sleep = keep_awake()
    progress_stop = threading.Event()
    progress_thread = None
    summary_process = None
    if request["action"] in {"research", "plan", "replan", "script", "episode", "episodes", "revise", "series_review",
                             "resume"} and not request.get("audio_job_id"):
        progress_thread = threading.Thread(target=watch, args=(root, job["id"], progress_stop), daemon=True)
        progress_thread.start()
        try:
            # The status briefs follow the interface language the job was started in (D-152).
            summary_process = start_monitor(root, job["id"], request.get("api_key"),
                                            ui_language=interface_language(request.get("ui_language")))
        except OSError:
            pass

    def update(manifest):
        job["run"] = manifest.model_dump(mode="json")
        progress = read_json(manifest_path(root, manifest.run_id).parent / "progress.json", {})
        if progress.get("phase") in {"foundation_research", "research"}:
            job["progress"] = progress
        elif job.get("progress", {}).get("phase") == "foundation_research":
            job.pop("progress", None)
        write_json(job_path, job)
        if request["action"] in {"plan", "replan"}:
            write_json(root / "studio/outline.json", {"run_id": manifest.run_id})

    token = run_observer.set(update)
    def sample_progress(progress):
        job["progress"] = progress
        write_json(job_path, job)

    try:
        result = perform(root, request, sample_progress)
        progressed()
        job.update(result)
        run = result.get("run")
        job["status"] = run["status"] if run else "completed"
        if run and run["status"] == "waiting_for_quota":
            # The Studio scheduler resumes a paused job once the named reset has passed: the reset of the provider
            # that failed, as the stage kept it (runner.failure_details), else a wait that grows with each resume.
            quota_error = next((r["error"] for r in run["stages"].values() if r.get("error")), None) or {}
            job["retry_at"] = quota_retry_at(AppError(quota_error.get("message", ""), code=quota_error.get("code", "quota"),
                                                      details=quota_error.get("details") or {}),
                                             attempt=job.get("auto_resume_count", 0))
        if run and run["kind"] == "script" and run["status"] == "pending" and run["stages"]["planning"]["status"] == "completed":
            job["status"] = "review_ready"
        if run:
            errors = [r["error"]["message"] for r in run["stages"].values() if r.get("error")]
            if errors:
                job["message"] = errors[-1]
            if any(r.get("error", {}).get("code") == "teaching_research_required"
                   for r in run["stages"].values() if r.get("error")):
                job["research_gaps"] = gaps_in(manifest_path(root, run["run_id"]).parent)
    except (Exception, KeyboardInterrupt) as exc:
        progressed()
        job["status"] = exc.status if isinstance(exc, AppError) else "interrupted" if isinstance(exc, KeyboardInterrupt) else "failed"
        job["error_code"] = exc.code if isinstance(exc, AppError) else "interrupted" if isinstance(exc, KeyboardInterrupt) else "processing_failed"
        job["message"] = str(exc) if isinstance(exc, AppError) else "Auftrag unterbrochen oder Verarbeitung fehlgeschlagen. Gespeicherten Stand prüfen."
        if isinstance(exc, AppError):
            logger("worker").warning("Auftrag %s angehalten (%s): %s", job.get("id"), exc.code, exc)
            if exc.status == "waiting_for_quota":
                job["retry_at"] = quota_retry_at(exc, attempt=job.get("auto_resume_count", 0))
        elif not isinstance(exc, KeyboardInterrupt):
            receipt = record_failure(root / "studio", "worker", exc,
                                     secrets=(request.get("api_key") or "", request.get("google_key") or "",
                                              request.get("anthropic_key") or "", request.get("perplexity_key") or "",
                                              request.get("core_key") or "", request.get("elevenlabs_key") or ""))
            logger("worker").error("Auftrag %s fehlgeschlagen: %s", job.get("id"), type(exc).__name__, exc_info=exc)
            if receipt:
                job["message"] += f" Technische Details: {receipt.relative_to(root).as_posix()}"
        for key in (request.get("api_key"), request.get("google_key"), request.get("anthropic_key"),
                    request.get("perplexity_key"), request.get("core_key"), request.get("elevenlabs_key")):
            if key:
                job["message"] = job["message"].replace(key, "[Key verborgen]")
    finally:
        if summary_process is not None:
            try:
                stop_process_tree(summary_process)
            except Exception:
                pass  # An optional monitor must not prevent saving the final job state.
        progress_stop.set()
        if progress_thread:
            progress_thread.join(timeout=3)
        run_observer.reset(token)
        progress = safe_script_progress(root, job.get("run"))
        if progress:
            job["progress"] = progress
        job["finished_at"] = now()
        write_json(job_path, job)
        allow_sleep()


if __name__ == "__main__":
    main()
