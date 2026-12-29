import contextlib
import errno
import http.client
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from podcast_automate import studio as studio_module
from podcast_automate.errors import AppError
from podcast_automate.models import Failure, RunManifest, StageRecord, TopicBrief
from podcast_automate.runner import manifest_path, outputs_valid
from podcast_automate.script_models import SeriesPlan
from podcast_automate.scripting import outline_hash, run_script
from podcast_automate.speech import AudioChoice, audio_generation_record
from podcast_automate.storage import (digest, file_hash, file_lock, init_project, project_hash, project_lock, read_yaml,
                                      write_json, write_yaml)
from podcast_automate.studio import HEAVY_FIELDS, BriefProposal, Studio, make_server, read_json, record_interruption
from podcast_automate.studio_worker import perform, probe_key
from tests import script_fixtures as fixtures
from tests.script_fixtures import example_plan, example_script

# Studio tests start real workers; a worker keeps Windows awake unless told not to (studio_worker, 2026-10-02).
_KEEP_AWAKE = patch.dict(os.environ, {"PLA_KEEP_AWAKE": "0"})
# The unguarded class, for the one test that starts a real worker on purpose (real_worker below).
REAL_POPEN = subprocess.Popen


class GuardedPopen(subprocess.Popen):
    """subprocess.Popen while these tests run, refusing a real Studio worker or a relaunched Studio. No test patch
    reaches such a process, so a refusal that regressed would run research or a script with the machine's real codex or
    claude CLI (2026-11-14 review). Every other process starts as before; a test that means to start a worker patches
    ``podcast_automate.studio.subprocess.Popen``, which takes this guard's place for its duration, or uses
    ``real_worker()`` for a worker that fails before any provider is reached."""

    def __init__(self, args, *rest, **kwargs):
        parts = [str(part) for part in args] if isinstance(args, (list, tuple)) else str(args).split()
        if "podcast_automate.studio_worker" in parts or parts[1:4] == ["-m", "podcast_automate", "studio"]:
            raise AssertionError(f"a test started a real Studio process ({' '.join(parts[1:4])}); "
                                 "patch podcast_automate.studio.subprocess.Popen")
        super().__init__(args, *rest, **kwargs)


_POPEN_GUARD = patch.object(subprocess, "Popen", GuardedPopen)


def real_worker():
    """Lift the guard for one start: only for a request whose real worker stops before any provider or GPU access."""
    return patch.object(subprocess, "Popen", REAL_POPEN)


def setUpModule():
    _KEEP_AWAKE.start()
    _POPEN_GUARD.start()


def tearDownModule():
    _POPEN_GUARD.stop()
    _KEEP_AWAKE.stop()


class OutlineGateTests(fixtures.ScriptProjectCase):
    def test_plan_stops_before_writing_and_cannot_be_resumed_without_approval(self):
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.model):
            planned = run_script(self.root, plan_only=True)
            self.assertEqual(self.calls, [SeriesPlan])
            self.assertEqual(planned.status, "pending")
            self.assertEqual(planned.stages["teaching"].attempts, 0)
            self.assertFalse((self.root / "episodes/ep_001/script.md").exists())
            with self.assertRaises(AppError) as denied:
                run_script(self.root, resume=True)
            self.assertEqual(denied.exception.code, "plan_approval_required")
            work = manifest_path(self.root, planned.run_id).parent
            with self.assertRaises(AppError) as stale:
                run_script(self.root, resume=True, approved_plan_hash="a stale tab")
            self.assertEqual(stale.exception.code, "plan_changed")
            completed = run_script(self.root, resume=True, approved_plan_hash=outline_hash(work))
            self.assertEqual(completed.status, "completed")
            # The outline, the story material, the orientation sheet and its check, a critique, the script review and the
            # series review; the story agent's session runs beside the pool (D-184).
            self.assertEqual(len(self.calls), 7)
            run_script(self.root, resume=True)
            self.assertEqual(len(self.calls), 7)

    def test_outline_feedback_changes_reviewed_hash_without_writing(self):
        def revised(prompt, output_type, directory, **kwargs):
            self.assertIn("Show the motivation first", prompt)
            self.assertIn("previous_outline", prompt)
            plan = example_plan()
            plan.explanation_path = "An opening problem leads into the concrete comparison."
            return plan, {}
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.model):
            first = run_script(self.root, plan_only=True)
        work = manifest_path(self.root, first.run_id).parent
        before = outline_hash(work)
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=revised):
            result = run_script(self.root, resume=True, plan_only=True, outline_feedback="Show the motivation first")
        self.assertNotEqual(outline_hash(work), before)
        self.assertEqual(result.stages["story"].attempts, 0)
        self.assertTrue(outputs_valid(self.root, result.stages["planning"]))
        with self.assertRaises(AppError):
            run_script(self.root, resume=True, approved_plan_hash=before)

    def test_studio_resume_of_interrupted_outline_does_not_grant_approval(self):
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.model):
            run = run_script(self.root, plan_only=True)
            result = perform(self.root, {"action": "resume", "run_id": run.run_id,
                                        "text": {"provider": "codex_cli"}})
        self.assertEqual(result["run"]["status"], "pending")
        self.assertEqual(self.calls, [SeriesPlan])
        self.assertFalse((manifest_path(self.root, run.run_id).parent / "plan_approval.json").exists())

    def test_studio_assistant_proposes_without_changing_the_brief(self):
        original = (self.root / "project.yaml").read_bytes()
        proposal = BriefProposal(message="Hier ist ein konkreter Vorschlag.", topic="New title",
            central_question="A deeper question?", prior_knowledge="None", depth_request="University depth",
            focus_questions=["Why?"], excluded_topics=[])
        with patch("podcast_automate.studio_worker.CodexAdapter.structured", return_value=(proposal, {})):
            result = perform(self.root, {"action":"assistant", "message":"Go deeper", "text":{}})
        self.assertEqual(result["proposal"]["topic"], "New title")
        self.assertEqual(original, (self.root / "project.yaml").read_bytes())
        self.assertIn("Go deeper", (self.root / "studio/chat.json").read_text())

    def test_the_assistant_learns_the_interface_language_and_the_settings_page_name(self):
        """D-152: the partner replies in the Studio's interface language when the user's own is unclear and names the
        settings page as the page does; the request's ui_language sets both, German without one. Only a trial brief
        (D-157) shows the trial key."""
        proposal = BriefProposal(message="A proposal.", topic="Title", central_question="Why?", prior_knowledge="",
                                 depth_request="Deep", focus_questions=[], excluded_topics=[])
        payloads = []

        def reply(adapter, prompt, *args, **kwargs):
            payloads.append((json.loads(prompt.rsplit("\n", 1)[1]), kwargs["prompt_version"]))
            return proposal, {}
        with patch("podcast_automate.studio_worker.CodexAdapter.structured", autospec=True, side_effect=reply):
            perform(self.root, {"action": "assistant", "message": "Help", "text": {}, "ui_language": "en"})
            perform(self.root, {"action": "assistant", "message": "Hilfe", "text": {}})
            write_yaml(self.root / "project.yaml", {**read_yaml(self.root / "project.yaml"), "trial": True})
            perform(self.root, {"action": "assistant", "message": "Kürzer", "text": {}, "ui_language": "de"})
        self.assertEqual([payload["studio"] for payload, _ in payloads],
                         [{"language": "English", "settings_page": "Settings"},
                          {"language": "German", "settings_page": "Einstellungen"},
                          {"language": "German", "settings_page": "Einstellungen"}])
        self.assertEqual({version for _, version in payloads}, {"studio_brief.v9-added-questions"})
        self.assertEqual([payload["brief"].get("trial") for payload, _ in payloads], [None, None, True])

    def test_worker_uses_selected_model_for_assistant_and_initial_research(self):
        from podcast_automate.studio import TextChoice
        selection = {"provider": "codex_cli", "model": "gpt-5.6-sol", "reasoning_effort": "high"}
        self.assertEqual(TextChoice().kwargs()["model"], "gpt-6.3-astra")
        self.assertEqual(TextChoice().kwargs()["reasoning_effort"], "xhigh")
        with patch("podcast_automate.studio_worker.run_research") as research:
            research.return_value.model_dump.return_value = {"status": "pending"}
            perform(self.root, {"action": "research", "text": selection})
            # Every Studio research run stops for the plan projection; only the research page approves it.
            research.assert_called_once_with(self.root, model="gpt-5.6-sol", reasoning_effort="high", plan_review="required")
        proposal = BriefProposal(message="A proposal.", topic="Title", central_question="Why?", prior_knowledge="",
                                 depth_request="Deep", focus_questions=[], excluded_topics=[])
        def reply(adapter, *args, **kwargs):
            self.assertEqual(adapter.settings.codex_model, "gpt-5.6-sol")
            self.assertEqual(adapter.reasoning_effort, "high")
            return proposal, {}
        with patch("podcast_automate.studio_worker.CodexAdapter.structured", autospec=True, side_effect=reply):
            perform(self.root, {"action": "assistant", "message": "Help", "text": selection})

    def test_the_worker_re_render_relies_on_the_saved_approval_instead_of_a_fresh_receipt(self):
        request = {"action": "audio", "episode": "ep_001", "text": {}, "script_hash": "s", "readable_hash": "r",
                   "config_hash": "c", "audio_settings": AudioChoice(voices=self.config.voice_profile).model_dump()}
        with patch("podcast_automate.studio_worker.run_episode_audio") as run:
            run.return_value.model_dump.return_value = {"status": "completed"}
            perform(self.root, {**request, "rerender": True})
            self.assertFalse(run.call_args.kwargs["approve_audio"])
            self.assertIn("gespeicherten Freigabe", run.call_args.kwargs["approval_note"])
            perform(self.root, request)
            self.assertTrue(run.call_args.kwargs["approve_audio"])
            self.assertIn("ausdrücklich", run.call_args.kwargs["approval_note"])

    def test_audio_hash_is_rechecked_inside_pipeline_before_gpu(self):
        from podcast_automate.episode_audio import run_episode_audio
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.model):
            run_script(self.root)
        with patch("podcast_automate.episode_audio.run_tts", side_effect=AssertionError("GPU must stay idle")):
            with self.assertRaises(AppError) as denied:
                run_episode_audio(self.root, episode="ep_001", approve_audio=True, expected_script_hash="old")
        self.assertEqual(denied.exception.code, "script_edited")

    def test_revising_one_episode_keeps_other_episodes_reviewable(self):
        from podcast_automate.episode_audio import reviewed_episode
        def multi_model(prompt, output_type, directory, **kwargs):
            value, metadata = self.model(prompt, output_type, directory, **kwargs)
            if output_type is SeriesPlan:
                second = value.episodes[0].model_copy(deep=True)
                second.episode_id = "ep_002"
                second.title = "Further consequences"
                value.episodes.append(second)
            return value, metadata
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=multi_model):
            first = run_script(self.root)
            self.assertEqual(first.status, "completed")
            second = run_script(self.root, revise="ep_002", feedback="Clarify the consequence")
            self.assertEqual(second.status, "completed")
        owner, script, _ = reviewed_episode(self.root, self.config, "ep_001")
        self.assertEqual(owner.run_id, first.run_id)
        self.assertEqual(script.episode_id, "ep_001")


class MemoryVault:
    """key_store.Vault's interface in memory, so no test reads or writes the system's credential store."""

    def __init__(self, entries=None, ready=True):
        self.entries, self.ready = dict(entries or {}), ready

    def available(self):
        return self.ready

    def load(self):
        return dict(self.entries) if self.ready else {}

    def save(self, kind, value):
        if not self.ready:
            return False
        if value:
            self.entries[kind] = value
        else:
            self.entries.pop(kind, None)
        return True


def stop_fake_workers(app):
    """Stop the workers a test started through a patched Popen. Their Mock has no process id: psutil refuses it on
    Linux and macOS (CI, 2026-11-01 to 11-09: five errors), and on Windows taskkill was run for it."""
    with patch("podcast_automate.studio.stop_process_tree"):
        app.stop_all()


def key_variables():
    """Every environment variable the Studio takes a key from, and the other secrets key_store knows, wherever the
    constants live."""
    from podcast_automate import key_store
    names = set((getattr(studio_module, "KEY_VARIABLES", None) or getattr(key_store, "KEY_VARIABLES", {})).values())
    return sorted(names | set(getattr(key_store, "SECRET_VARIABLES", ())))


def guard_studio_processes(test_case):
    """For the rest of ``test_case``: no key from the machine's environment and no real Studio process (see
    GuardedPopen). The Studio falls back to every key's variable (studio.KEY_VARIABLES); with ELEVENLABS_API_KEY set,
    the voice list asked ElevenLabs with the developer's key and the key states failed (2026-11-14 review)."""
    for target in (patch.dict(os.environ, {name: "" for name in key_variables()}),
                   patch.object(subprocess, "Popen", GuardedPopen)):
        target.start()
        test_case.addCleanup(target.stop)


class StudioHttpTests(unittest.TestCase):
    def setUp(self):
        guard_studio_processes(self)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        # Resolved as Studio() resolves it: its workers and jobs are keyed by that form (an 8.3 TEMP differs).
        self.workspace = Path(self.temp.name).resolve()
        self.root = self.workspace / "projects" / "example"
        self.config = TopicBrief(topic="A test project", voice_profile={"host_a":"Aiden", "host_b":"Vivian"})
        init_project(self.root, self.config)
        self.server = make_server(self.workspace, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.app = self.server.studio

    def request(self, path, data=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        base = {"X-Studio-Token":self.app.token, "Content-Type":"application/json"}
        base.update(headers or {})
        connection.request("GET" if data is None else "POST", path,
                           None if data is None else json.dumps(data), headers=base)
        response = connection.getresponse()
        body = response.read()
        result = response.status, body, dict(response.getheaders())
        connection.close()
        return result

    def test_no_key_of_the_machine_and_no_real_studio_process_reach_these_tests(self):
        """2026-11-14 review: with ELEVENLABS_API_KEY set on the developer's machine, the key states failed and the voice
        list asked ElevenLabs with that key; a refused start that regressed would have started a real worker."""
        with patch.dict(os.environ, {"ELEVENLABS_API_KEY": "sk_from_the_machine"}):
            # The variable set inside a test still counts, as the Studio's fallback should.
            self.assertEqual(self.app.key_source("elevenlabs"), "environment")
        self.assertEqual(self.app.key_states()["key_sources"], {kind: None for kind in self.app.key_states()["key_sources"]})
        for command in ([sys.executable, "-m", "podcast_automate.studio_worker", str(self.root)],
                        [sys.executable, "-m", "podcast_automate", "studio", str(self.workspace), "--no-browser"]):
            with self.subTest(command=command[1:4]), self.assertRaises(AssertionError):
                subprocess.Popen(command)
        with patch("podcast_automate.studio.subprocess.Popen") as process:
            subprocess.Popen([sys.executable, "-m", "podcast_automate.studio_worker", str(self.root)])
        process.assert_called_once()
        quick = subprocess.run([sys.executable, "-c", "print('ok')"], capture_output=True, text=True, check=True)
        self.assertEqual(quick.stdout.strip(), "ok")

    def test_every_page_names_what_needs_the_missing_openrouter_key(self):
        """The user's wish of 2026-10-04: the Studio keeps the OpenRouter key in memory only, a fresh page after a
        restart said nothing of it, and Jev in the gap probe went without it unseen. Every page carries what needs the
        key, per project, until one is there."""
        from podcast_automate.execution import set_jev_probe
        other = self.workspace / "projects" / "second"
        init_project(other, TopicBrief(topic="Second project", voice_profile={"host_a": "Aiden", "host_b": "Vivian"}))
        write_json(self.root / "studio/audio.json",
                   AudioChoice(provider="openrouter_gemini_tts", voices={"host_a": "Sadaltager", "host_b": "Aoede"}).model_dump())
        set_jev_probe(self.root, True)
        write_json(other / "studio/text.json", {"provider": "openrouter", "model": "anthropic/claude-sonnet-5.5"})
        # Each row names the key it waits for (2026-10-06: Gemini through Google needs the Google key instead).
        expected = [{"need": "gemini_audio", "projects": ["A test project"], "key": "openrouter"},
                    {"need": "jev", "projects": ["A test project"], "key": "openrouter"},
                    {"need": "openrouter_text", "projects": ["Second project"], "key": "openrouter"}]
        with patch.dict(os.environ):
            os.environ.pop("OPENROUTER_API_KEY", None)
            for path in ("/api/bootstrap", "/api/projects", "/api/projects/example", "/api/settings"):
                with self.subTest(path=path):
                    self.assertEqual(json.loads(self.request(path)[1])["key_reminder"], expected)
            self.app.key = "test-key"
            self.assertEqual(json.loads(self.request("/api/projects")[1])["key_reminder"], [])

    def test_a_google_recording_waits_for_the_google_key_which_reaches_only_its_steps(self):
        """Gemini through Google (2026-10-06) speaks with its own key: the reminder and the queue name it, /api/key
        stores it apart from the OpenRouter key, and only audio, resume and the check receive it."""
        write_json(self.root / "studio/audio.json", AudioChoice(provider="google_gemini_tts",
                   voices={"host_a": "Erinome", "host_b": "Sadachbia"}, alternate_roles=True).model_dump())
        self.publish_episode()
        write_json(self.root / "studio/audio_queue.json", [{"episode": "ep_001", "queued_at": "2026-10-06T10:00:00+00:00",
                                                           "data": {}}])
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "", "GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": "",
                                     "PERPLEXITY_API_KEY": "", "PLA_CORE_API_KEY": ""}):
            self.app.key = "or-key"
            detail = json.loads(self.request("/api/projects/example")[1])
            self.assertEqual(detail["key_reminder"], [{"need": "google_audio", "projects": ["A test project"], "key": "google"}])
            self.assertEqual(detail["audio_queue"][0], {"episode": "ep_001", "position": 1,
                             "queued_at": "2026-10-06T10:00:00+00:00", "waiting": "key", "key": "google"})
            status, body, _ = self.request("/api/key", {"key": "AIza-google-test-key-0123", "kind": "google"})
            # A server without a credential store keeps both keys for the session only (D-167).
            self.assertEqual(json.loads(body), {"key_available": True, "google_key_available": True,
                                                "anthropic_key_available": False, "perplexity_key_available": False,
                                                "core_key_available": False, "elevenlabs_key_available": False,
                                                "key_vault": False,
                                                "key_sources": {"openrouter": "session", "google": "session",
                                                                "anthropic": None, "perplexity": None, "core": None,
                                                                "elevenlabs": None}})
            self.assertEqual((self.app.key, self.app.google_key), ("or-key", "AIza-google-test-key-0123"))
            self.assertEqual(json.loads(self.request("/api/projects/example")[1])["audio_queue"][0]["waiting"], "place")
            # A key pasted into the chat never reaches a model.
            status, body, _ = self.request("/api/projects/example/start",
                                           {"action": "assistant", "message": "Mein Key: AIzaSyA-1234567890abcdefghijklmnop"})
            self.assertEqual(json.loads(body)["code"], "credential_in_prompt")
            with patch("podcast_automate.studio.subprocess.Popen") as process:
                process.return_value.stdin = io.StringIO()
                process.return_value.stdin.close = Mock()
                process.return_value.poll.return_value = None
                status, body, _ = self.request("/api/projects/example/start", {"action": "check"})
                self.assertEqual(status, 200, body)
                self.assertEqual(json.loads(process.return_value.stdin.getvalue())["google_key"], "AIza-google-test-key-0123")
            stop_fake_workers(self.app)

    def test_every_key_is_kept_in_the_credential_store_across_a_restart(self):
        """D-167: a key entered once goes into the system's credential store, the next server loads it before any page
        asks, and removing it removes the entry. Without a store the keys last for the session, and a Studio built
        without one (every other test) never opens the system's own."""
        self.assertIsNone(self.app.vault, "make_server opens no store unless serve() hands it one")
        vault = MemoryVault()
        self.app.vault = vault
        self.app.load_stored_keys()
        with patch.dict(os.environ, {"PLA_CORE_API_KEY": "", "OPENROUTER_API_KEY": ""}):
            self.assertIsNone(self.app.server_state()["core"])
            status, body, _ = self.request("/api/key", {"key": "core-test-key-0123", "kind": "core"})
            states = json.loads(body)
            self.assertEqual((status, states["core_key_available"], states["key_sources"]["core"], states["key_vault"]),
                             (200, True, "vault", True))
            self.request("/api/key", {"key": "sk-or-test-key-0123", "kind": "openrouter"})
            self.assertEqual(vault.entries, {"core": "core-test-key-0123", "openrouter": "sk-or-test-key-0123"})
            restarted = Studio(self.workspace, vault=vault)
            restarted.load_stored_keys()
            self.assertEqual((restarted.core_key, restarted.key, restarted.key_source("core")),
                             ("core-test-key-0123", "sk-or-test-key-0123", "vault"))
            self.assertEqual(restarted.server_state()["core"]["limit"], 1000)
            self.assertIn("core-test-key-0123", restarted.stored_keys())
            # The CORE key reaches a worker on standard input, never in its arguments, and never through the chat.
            status, body, _ = self.request("/api/projects/example/start",
                                           {"action": "assistant", "message": "Key: core-test-key-0123"})
            self.assertEqual(json.loads(body)["code"], "credential_in_prompt")
            with patch("podcast_automate.studio.subprocess.Popen") as process:
                process.return_value.stdin = io.StringIO()
                process.return_value.stdin.close = Mock()
                process.return_value.poll.return_value = None
                status, body, _ = self.request("/api/projects/example/start", {"action": "check"})
                self.assertEqual(status, 200, body)
                self.assertEqual(json.loads(process.return_value.stdin.getvalue())["core_key"], "core-test-key-0123")
                self.assertNotIn("core-test-key-0123", " ".join(map(str, process.call_args.args[0])))
            stop_fake_workers(self.app)
            self.request("/api/key", {"key": "", "kind": "core"})
            self.assertEqual(vault.entries, {"openrouter": "sk-or-test-key-0123"})
            self.assertIsNone(self.app.key_source("core"))
            bare = Studio(self.workspace, vault=MemoryVault(ready=False))
            bare.load_stored_keys()
            bare.set_key("core", "core-test-key-0123")
            self.assertEqual((bare.key_source("core"), bare.key_states()["key_vault"]), ("session", False))

    def test_the_anthropic_key_stays_in_memory_and_a_billed_start_needs_a_money_limit(self):
        """D-145, D-146: Claude on the user's key is set up like the other keys, never pasted into the chat, and a
        billed text model starts no worker before the project has a money limit."""
        key = "sk-ant-api03-test-key-0123456789"
        write_json(self.root / "studio/text.json", {"provider": "claude_api", "model": "claude-sonnet-5-5",
                                                   "reasoning_effort": "high", "max_output_tokens": 32768})
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            reminder = json.loads(self.request("/api/projects/example")[1])["key_reminder"]
            self.assertIn({"need": "anthropic_text", "projects": ["A test project"], "key": "anthropic"}, reminder)
            status, body, _ = self.request("/api/key", {"key": key, "kind": "anthropic"})
            self.assertEqual((status, json.loads(body)["anthropic_key_available"]), (200, True))
            self.assertEqual(self.app.anthropic_key, key)
            status, body, _ = self.request("/api/projects/example/start",
                                           {"action": "assistant", "message": "Mein Key: sk-ant-api03-other-key-0123456789"})
            self.assertEqual(json.loads(body)["code"], "credential_in_prompt")
            with patch("podcast_automate.studio.subprocess.Popen") as process:
                status, body, _ = self.request("/api/projects/example/start", {"action": "plan"})
                self.assertEqual((status, json.loads(body)["code"]), (400, "cost_limit_required"))
                process.assert_not_called()
                config = read_yaml(self.root / "project.yaml")
                config["research_limits"]["cost_usd"] = 30.0
                write_yaml(self.root / "project.yaml", config)
                process.return_value.stdin = io.StringIO()
                process.return_value.stdin.close = Mock()
                process.return_value.poll.return_value = None
                status, body, _ = self.request("/api/projects/example/start", {"action": "plan"})
                self.assertEqual(status, 200, body)
                handed = json.loads(process.return_value.stdin.getvalue())
                self.assertEqual(handed["anthropic_key"], key)
                self.assertNotIn(key, " ".join(map(str, process.call_args.args[0])))
            stop_fake_workers(self.app)

    def test_a_work_arrives_as_raw_bytes_and_only_as_octet_stream(self):
        # 2026-10-01: a book PDF from the library is far beyond the JSON upload's 4 MB.
        from urllib.parse import quote
        book = b"%PDF-1.4 " + b"x" * (6 * 1024 * 1024)
        path = f"/api/projects/example/work?citation={quote('Morris: Why the West Rules (2010)')}&task=unknown_task"

        def post(body, content_type, token=None):
            connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
            connection.request("POST", path, body, headers={"X-Studio-Token": token or self.app.token, "Content-Type": content_type})
            response = connection.getresponse()
            result = response.status, json.loads(response.read())
            connection.close()
            return result
        self.assertEqual(post(book, "text/plain")[0], 400, "only a type that needs the browser's preflight is taken")
        self.assertEqual(post(book, "application/octet-stream", token="wrong")[0], 403)
        status, result = post(book, "application/octet-stream")
        self.assertEqual(status, 200)
        self.assertEqual((result["work"]["citation"], result["work"]["bytes"], result["work"]["tasks"]),
                         ("Morris: Why the West Rules (2010)", len(book), []), "a question the run does not know is dropped")
        self.assertEqual((self.root / result["work"]["path"]).read_bytes(), book)
        self.assertEqual(json.loads(self.request("/api/projects/example")[1])["works"]["provided"][0]["id"], result["work"]["id"])

    def publish_episode(self, episode="ep_001"):
        """The two files a published episode always has; nothing here is approved for audio."""
        script = example_script()
        write_yaml(self.root / "episodes" / episode / "script.yaml", script.model_dump())
        (self.root / "episodes" / episode / "script.md").write_text("# " + script.title, encoding="utf-8")

    def test_the_plan_approval_route_writes_a_run_bound_receipt_only_for_a_waiting_research_plan(self):
        from podcast_automate.research_ledger import save_value
        from podcast_automate.run_budget import read_plan_approval
        from tests.question_fixtures import task_value
        work = self.root / "runs/run_plan"
        write_yaml(work / "run_manifest.yaml", RunManifest(run_id="run_plan", kind="research", project_hash="0" * 64,
                                                           input_hash="b" * 64, stages={}).model_dump(mode="json"))
        plan = {"tasks": [task_value("task_a"), task_value("task_b")]}
        save_value(work / "question_research/state.json", {"plan": plan, "phase": "awaiting_plan_approval", "tasks": {}})
        status, body, _ = self.request("/api/projects/example/approve", {"kind": "plan", "run_id": "run_plan", "max_tasks": 1})
        self.assertEqual(status, 200, body)
        receipt = read_plan_approval(work)
        self.assertEqual((receipt.run_id, receipt.input_hash, receipt.plan_hash, receipt.max_tasks, receipt.source),
                         ("run_plan", "b" * 64, digest(plan), 1, "studio"))
        self.assertEqual(json.loads(body)["plan"]["max_tasks"], 1)
        # The route answers a rejected cap with 400; the cap rules themselves are pinned on approve_research_plan.
        self.assertEqual(self.request("/api/projects/example/approve",
                                      {"kind": "plan", "run_id": "run_plan", "max_tasks": 0})[0], 400)
        self.assertEqual(read_plan_approval(work).max_tasks, 1, "a rejected request leaves the receipt alone")
        # Without a cap the receipt approves the shown plan as it is; a running plan takes no cap any more.
        self.assertEqual(self.request("/api/projects/example/approve", {"kind": "plan", "run_id": "run_plan"})[0], 200)
        self.assertIsNone(read_plan_approval(work).max_tasks)
        save_value(work / "question_research/state.json", {"plan": plan, "phase": "questions", "tasks": {}})
        self.assertEqual(self.request("/api/projects/example/approve",
                                      {"kind": "plan", "run_id": "run_plan", "max_tasks": 1})[0], 400)
        script = self.root / "runs/run_script"
        write_yaml(script / "run_manifest.yaml", RunManifest(run_id="run_script", kind="script", project_hash="0" * 64,
                                                             input_hash="b" * 64, stages={}).model_dump(mode="json"))
        self.assertEqual(self.request("/api/projects/example/approve", {"kind": "plan", "run_id": "run_script"})[0], 400)
        self.assertFalse((script / "plan_approval.json").exists())
        self.assertEqual(self.request("/api/projects/example/approve", {"kind": "plan", "run_id": "run_plan"},
                                      {"X-Studio-Token": "wrong"})[0], 403)

    def outline(self, approved=True):
        """An outline run of two episodes as the Studio's outline page reads it."""
        plan = example_plan()
        plan.episodes.append(plan.episodes[0].model_copy(update={"episode_id": "ep_002", "title": "The second"}))
        work = self.root / "runs/run_outline"
        write_json(work / "series_plan.json", plan.model_dump())
        for name in ("knowledge_model.json", "inputs.json", "script_request.json"):
            write_json(work / name, {"name": name})
        planning = StageRecord(status="completed")
        write_yaml(work / "run_manifest.yaml", RunManifest(run_id="run_outline", kind="script", project_hash="0" * 64,
                                                           input_hash="c" * 64, status="pending",
                                                           stages={"planning": planning}).model_dump(mode="json"))
        write_json(self.root / "studio/outline.json", {"run_id": "run_outline"})
        if approved:
            write_json(work / "plan_approval.json", {"plan_hash": outline_hash(work), "approved_at": "2026-11-01T00:00:00Z"})
        return work, plan

    def published(self, episode, run_id, plan_file):
        """``episode`` published by ``run_id``, whose series plan is ``plan_file``'s (a run from the outline)."""
        work = self.root / "runs" / run_id
        work.mkdir(parents=True, exist_ok=True)
        (work / "series_plan.json").write_bytes(plan_file.read_bytes())
        write_yaml(self.root / "episodes" / episode / "script.yaml", example_script().model_dump())
        (self.root / "episodes" / episode / "script.md").write_text("# A model compares possibilities\n", encoding="utf-8")
        write_json(self.root / "episodes" / episode / "latest.json", {"run_id": run_id, "episode_ids": [episode]})

    def test_the_outline_page_writes_episodes_in_order_and_then_reviews_the_series(self):
        """D-184: the episodes of an approved outline are written one run each, in order, and the series review reads
        them once all are published; the writer switch and the teaching redesign are gone."""
        work, plan = self.outline(approved=False)
        outline = json.loads(self.request("/api/projects/example")[1])["outline"]
        self.assertEqual([(row["episode_id"], row["run_id"]) for row in outline["episodes"]],
                         [("ep_001", None), ("ep_002", None)])
        self.assertEqual(outline["next_episode"], "ep_001")
        self.assertIsNone(outline["series_review"])
        self.assertNotIn("writer", outline)
        status, body, _ = self.request("/api/projects/example/start", {"action": "episode"})
        self.assertEqual((status, json.loads(body)["code"]), (400, "plan_approval_required"))
        write_json(work / "plan_approval.json", {"plan_hash": outline_hash(work), "approved_at": "2026-11-01T00:00:00Z"})
        status, body, _ = self.request("/api/projects/example/start", {"action": "series_review"})
        self.assertEqual((status, json.loads(body)["code"]), (400, "series_incomplete"))
        self.assertEqual(self.request("/api/projects/example/start", {"action": "episode", "episode": "ep_404"})[0], 400)
        with patch("podcast_automate.studio.subprocess.Popen") as process:
            process.return_value.stdin = io.StringIO()
            process.return_value.stdin.close = Mock()
            process.return_value.poll.return_value = None
            status, body, _ = self.request("/api/projects/example/start", {"action": "episodes"})
            self.assertEqual(status, 200, body)
            sent = json.loads(process.return_value.stdin.getvalue())
            self.assertEqual((sent["action"], sent["run_id"]), ("episodes", "run_outline"))
        stop_fake_workers(self.app)
        # An episode published from another outline does not count; one from this outline does.
        other = self.root / "runs/run_other_plan/series_plan.json"
        write_json(other, {"episodes": []})
        self.published("ep_001", "run_other_plan", other)
        self.assertEqual(json.loads(self.request("/api/projects/example")[1])["outline"]["next_episode"], "ep_001")
        self.published("ep_001", "run_ep1", work / "series_plan.json")
        self.published("ep_002", "run_ep2", work / "series_plan.json")
        outline = json.loads(self.request("/api/projects/example")[1])["outline"]
        self.assertEqual([row["run_id"] for row in outline["episodes"]], ["run_ep1", "run_ep2"])
        self.assertIsNone(outline["next_episode"])
        status, body, _ = self.request("/api/projects/example/start", {"action": "episode"})
        self.assertEqual((status, json.loads(body)["code"]), (400, "series_written"))
        # The series review's verdict per episode reaches the page through its pointer.
        review = self.root / "runs/run_review"
        write_yaml(review / "run_manifest.yaml", {"run_id": "run_review", "kind": "series_review", "status": "completed"})
        write_json(review / "inputs.json", {"outline_run_id": "run_outline",
                                            "episode_runs": {"ep_001": "run_ep1", "ep_002": "run_ep2"}})
        issue = {"category": "structure", "segment_ids": [], "reason": "progression: repeats episode 1"}
        write_json(review / "series_review.json", {"report": {"status": "blocked", "advisories": []},
                                                   "episode_issues": {"ep_002": [issue]}})
        write_json(self.root / "episodes/series_review.json", {"outline_run_id": "run_outline", "run_id": "run_review"})
        verdict = json.loads(self.request("/api/projects/example")[1])["outline"]["series_review"]
        self.assertEqual((verdict["status"], verdict["verdict"], verdict["episode_issues"]),
                         ("completed", "blocked", {"ep_002": [issue]}))
        # The writer switch and the teaching redesign are gone.
        self.assertEqual(self.request("/api/projects/example/writer", {"writer": "agent"})[0], 404)
        self.assertEqual(self.request("/api/projects/example/approve", {"kind": "teaching_redesign",
                                                                         "run_id": "run_outline"})[0], 400)

    def test_a_resumed_episode_of_all_remaining_goes_on_with_the_series(self):
        """2026-11-04: Orlagau v2's ep_003 of "alle weiteren Folgen" stopped at its review and an allowance resumed it;
        the resume finished ep_003 alone, and ep_004 to ep_013 were never begun. A resume of such a run, or of a resume
        of it that stopped again, carries the outline on; one of a single episode, of another outline's run or of an
        outline no longer approved does not. The worker then writes the remaining episodes and the series review."""
        work, _ = self.outline()
        run = self.root / "runs/run_ep1"
        write_yaml(run / "run_manifest.yaml", RunManifest(run_id="run_ep1", kind="script", project_hash="0" * 64,
                                                          input_hash="d" * 64, status="blocked",
                                                          stages={}).model_dump(mode="json"))
        write_json(run / "script_request.json", {"episode": "ep_001", "require_plan_approval": False, "execution": {}})
        (run / "series_plan.json").write_bytes((work / "series_plan.json").read_bytes())

        def resume(stopped):
            write_json(self.root / "studio/job.json", {"id": "stopped", "status": "blocked",
                                                       "run": {"run_id": "run_ep1", "kind": "script"}, **stopped})
            with patch("podcast_automate.studio.subprocess.Popen") as process:
                process.return_value.stdin = io.StringIO()
                process.return_value.stdin.close = Mock()
                process.return_value.poll.return_value = None
                job = self.app.start("example", {"action": "resume", "run_id": "run_ep1"})
                sent = json.loads(process.return_value.stdin.getvalue())
            self.app.workers.clear()
            return sent.get("series"), job.get("series")
        self.assertEqual(resume({"action": "episodes"}), ("run_outline", True))
        self.assertEqual(resume({"action": "resume", "series": True}), ("run_outline", True))
        self.assertEqual(resume({"action": "episode"}), (None, None))
        (run / "series_plan.json").write_text("{}", encoding="utf-8")
        self.assertEqual(resume({"action": "episodes"}), (None, None), "a run of another outline")
        (run / "series_plan.json").write_bytes((work / "series_plan.json").read_bytes())
        (work / "plan_approval.json").unlink()
        self.assertEqual(resume({"action": "episodes"}), (None, None), "an outline no longer approved")
        # The worker finishes the stopped run, then writes ep_002 and reviews the series, as "episodes" would have.
        with patch("podcast_automate.studio_worker.run_script", side_effect=episode_run()) as written, \
                patch("podcast_automate.studio_worker.outline_episodes", return_value=unwritten("ep_001", "ep_002")), \
                patch("podcast_automate.studio_worker.next_episode", return_value=None), \
                patch("podcast_automate.studio_worker.express_published") as express, \
                patch("podcast_automate.studio_worker.series_review_after", return_value={"status": "completed"}):
            result = perform(self.root, {"action": "resume", "run_id": "run_ep1", "series": "run_outline", "text": {}})
        self.assertEqual([(call.kwargs.get("run_id"), call.kwargs.get("episode"), call.kwargs.get("outline_run"))
                          for call in written.call_args_list], [("run_ep1", None, None), (None, "ep_002", "run_outline")])
        self.assertEqual(express.call_count, 2, "each episode's reading is placed once")
        self.assertEqual(result["series_review"], {"status": "completed"})
        # A resumed run that stops again ends the job there, as "episodes" stops where one stops.
        with patch("podcast_automate.studio_worker.run_script", side_effect=episode_run("blocked")) as written, \
                patch("podcast_automate.studio_worker.outline_episodes", return_value=unwritten("ep_001", "ep_002")), \
                patch("podcast_automate.studio_worker.express_published") as express:
            result = perform(self.root, {"action": "resume", "run_id": "run_ep1", "series": "run_outline", "text": {}})
        self.assertEqual((written.call_count, result["run"]["status"]), (1, "blocked"), "a run that stops again")
        self.assertEqual((express.call_count, list(result)), (0, ["run"]))
        # One that ended while it published its episode is finished first; the rest follows.
        with patch("podcast_automate.studio_worker.run_script", side_effect=episode_run()) as written, \
                patch("podcast_automate.studio_worker.outline_episodes", return_value=unwritten("ep_002")), \
                patch("podcast_automate.studio_worker.next_episode", return_value=None), \
                patch("podcast_automate.studio_worker.express_published") as express, \
                patch("podcast_automate.studio_worker.series_review_after", return_value={"status": "completed"}):
            perform(self.root, {"action": "resume", "run_id": "run_ep1", "series": "run_outline", "text": {}})
        self.assertEqual([(call.kwargs.get("run_id"), call.kwargs.get("episode")) for call in written.call_args_list],
                         [("run_ep1", None), (None, "ep_002")])
        self.assertEqual(express.call_count, 2)

    def test_a_revision_from_the_reader_may_carry_its_own_length(self):
        """2026-11-08: Geld verstehen ep_003 was to be retold in about 38 of its planned 58 minutes. The reader shows
        the planned length; a revision with minutes sends them to the worker, which hands them to run_script; outside
        10 to 60 the Studio refuses before a worker starts, and without minutes the plan's length stays."""
        write_yaml(self.root / "episodes/ep_001/script.yaml", example_script().model_dump())
        (self.root / "episodes/ep_001/script.md").write_text("# " + example_script().title, encoding="utf-8")
        self.assertIsNone(json.loads(self.request("/api/projects/example")[1])["episodes"][0]["planned_minutes"])
        write_yaml(self.root / "episodes/ep_001/episode_plan.yaml", {"target_minutes": 58.0})
        self.assertEqual(json.loads(self.request("/api/projects/example")[1])["episodes"][0]["planned_minutes"], 58.0)

        def revise(**extra):
            write_json(self.root / "studio/job.json", {"id": "done", "status": "completed", "run": None})
            with patch("podcast_automate.studio.subprocess.Popen") as process:
                process.return_value.stdin = io.StringIO()
                process.return_value.stdin.close = Mock()
                process.return_value.poll.return_value = None
                self.app.start("example", {"action": "revise", "episode": "ep_001", "message": "Kürzer.", **extra})
                sent = json.loads(process.return_value.stdin.getvalue())
            self.app.workers.clear()
            return sent
        self.assertEqual(revise(minutes=38)["minutes"], 38)
        self.assertNotIn("minutes", revise())
        for wrong in (5, 61, "38", True):
            with self.assertRaises(AppError) as refused:
                revise(minutes=wrong)
            self.assertEqual(refused.exception.code, "invalid_revision", wrong)
        finished = Mock(status="completed")
        finished.model_dump.return_value = {"status": "completed"}
        with patch("podcast_automate.studio_worker.run_script", return_value=finished) as written, \
                patch("podcast_automate.studio_worker.express_published"):
            perform(self.root, {"action": "revise", "episode": "ep_001", "message": "Kürzer.", "minutes": 38, "text": {}})
            perform(self.root, {"action": "revise", "episode": "ep_001", "message": "Kürzer.", "text": {}})
        self.assertEqual([call.kwargs["minutes"] for call in written.call_args_list], [38, None])

    def test_revisions_asked_for_while_the_project_works_wait_in_order_and_start_when_it_is_free(self):
        """2026-11-08: Geld verstehen's ep_002 and ep_004 revisions could not be asked for while the ep_003 revision
        ran for hours. Now each waits in the project's queue with its feedback and length; the scheduler starts them
        one at a time, in the order asked, once nothing of the project runs (D-191)."""
        def worker(running=True):
            process = Mock(stdin=io.StringIO())
            process.stdin.close = Mock()
            process.poll.return_value = None if running else 0
            return process
        launched = []

        def launch(*args, **kwargs):
            launched.append(worker())
            return launched[-1]
        write_json(self.root / "studio/job.json", {"id": "running", "action": "revise", "status": "running", "run": None})
        self.app.workers[self.root] = (worker(), False)
        with patch("podcast_automate.studio.subprocess.Popen", side_effect=launch):
            first = self.app.start("example", {"action": "revise", "episode": "ep_002", "message": "Weniger DJI.",
                                               "minutes": 36})
            self.app.start("example", {"action": "revise", "episode": "ep_004", "message": "Bastelzimmer bleibt.",
                                       "minutes": 30})
            self.assertEqual((first["queued"], first["position"], launched), (True, 1, []))
            detail = json.loads(self.request("/api/projects/example")[1])
            self.assertEqual([(row["episode"], row["position"], row["minutes"], row["message"])
                              for row in detail["revision_queue"]],
                             [("ep_002", 1, 36, "Weniger DJI."), ("ep_004", 2, 30, "Bastelzimmer bleibt.")])
            self.assertFalse(detail["revisions_held"])
            self.assertEqual(self.app.start_revisions(), [], "the project still works")

            # The run ends: the first waiting revision starts with its own feedback and length, the second waits.
            self.app.workers[self.root] = (worker(running=False), False)
            write_json(self.root / "studio/job.json", {"id": "running", "action": "revise", "status": "completed",
                                                       "run": {"kind": "script", "run_id": "run_done"}})
            self.assertEqual(self.app.start_revisions(), [("example", "ep_002")])
            sent = json.loads(launched[0].stdin.getvalue())
            self.assertEqual((sent["action"], sent["episode"], sent["message"], sent["minutes"]),
                             ("revise", "ep_002", "Weniger DJI.", 36))
            self.assertEqual([row["episode"] for row in self.app.detail("example")["revision_queue"]], ["ep_004"])
            self.assertEqual(self.app.start_revisions(), [], "one text run of a project at a time")

            # It stops for a decision: the next revision would take its stop card, so the queue waits.
            self.app.workers[self.root] = (worker(running=False), False)
            write_json(self.root / "studio/job.json", {"id": "second", "action": "revise", "status": "blocked",
                                                       "run": {"kind": "script", "run_id": "run_stopped"}})
            self.assertEqual(self.app.start_revisions(), [])
            self.assertTrue(self.app.detail("example")["revisions_held"])
            # Asked for directly now, a revision still queues behind the waiting one, so the order holds.
            self.assertEqual(self.app.start("example", {"action": "revise", "episode": "ep_001", "message": "Leicht."})
                             ["position"], 2)
            self.assertEqual(len(launched), 1)

            # The stopped run is resumed and done; a waiting request refused by start's rules keeps its reason and
            # the next one goes on.
            write_json(self.root / "studio/job.json", {"id": "second", "action": "resume", "status": "completed",
                                                       "run": {"kind": "script", "run_id": "run_stopped"}})
            rows = read_json(self.root / "studio/revision_queue.json")
            rows[0]["data"]["minutes"] = 5
            write_json(self.root / "studio/revision_queue.json", rows)
            self.assertEqual(self.app.start_revisions(), [])
            self.assertEqual(self.app.detail("example")["revision_queue"][0]["error_code"], "invalid_revision")
            self.assertEqual(self.app.start_revisions(), [("example", "ep_001")])
        status, body, _ = self.request("/api/projects/example/revision_queue", {"episode": "ep_004"})
        self.assertEqual((status, json.loads(body)["revision_queue"]), (200, []))

    def test_the_remaining_episodes_may_wait_behind_revisions_at_their_own_length(self):
        """2026-11-08: the rest of Geld verstehen's first season was to follow its last queued revision overnight, at
        about 35 minutes instead of the outline's 44 to 48 (D-192). „Alle weiteren Folgen“ asked for while the project
        works waits behind the revisions asked before it, starts after them with its length and leaves the queue as it
        starts; the worker gives every episode it writes that length, also when a resumed episode carries the series
        on."""
        self.outline()

        def worker(running=True):
            process = Mock(stdin=io.StringIO())
            process.stdin.close = Mock()
            process.poll.return_value = None if running else 0
            return process
        launched = []

        def launch(*args, **kwargs):
            launched.append(worker())
            return launched[-1]

        def finished(run_id):
            self.app.workers[self.root] = (worker(running=False), False)
            write_json(self.root / "studio/job.json", {"id": run_id, "action": "revise", "status": "completed",
                                                       "run": {"kind": "script", "run_id": run_id}})
        write_json(self.root / "studio/job.json", {"id": "running", "action": "revise", "status": "running", "run": None})
        self.app.workers[self.root] = (worker(), False)
        with patch("podcast_automate.studio.subprocess.Popen", side_effect=launch):
            self.app.start("example", {"action": "revise", "episode": "ep_001", "message": "Kürzer.", "minutes": 30})
            queued = self.app.start("example", {"action": "episodes", "minutes": 35})
            self.assertEqual((queued["queued"], queued["key"], queued["position"], launched), (True, "episodes", 2, []))
            with self.assertRaises(AppError) as refused:
                self.app.start("example", {"action": "episodes", "minutes": 5})
            self.assertEqual(refused.exception.code, "invalid_revision")
            detail = json.loads(self.request("/api/projects/example")[1])
            self.assertTrue(detail["queues_series"])
            self.assertEqual([(row["key"], row["action"], row["episode"], row["minutes"])
                              for row in detail["revision_queue"]],
                             [("ep_001", "revise", "ep_001", 30), ("episodes", "episodes", None, 35)])
            # The project is free: the revision asked first starts first, then the remaining episodes at their length.
            finished("run_revised")
            self.assertEqual(self.app.start_revisions(), [("example", "ep_001")])
            finished("run_revised_done")
            self.assertEqual(self.app.start_revisions(), [("example", "episodes")])
            sent = json.loads(launched[1].stdin.getvalue())
            self.assertEqual((sent["action"], sent["run_id"], sent["minutes"]), ("episodes", "run_outline", 35))
            self.assertEqual(self.app.detail("example")["revision_queue"], [], "a started row no longer waits")
            # Queued again, the row is taken out by its key.
            finished("run_series")
            self.app.workers[self.root] = (worker(), False)
            self.app.start("example", {"action": "episodes"})
        status, body, _ = self.request("/api/projects/example/revision_queue", {"key": "episodes"})
        self.assertEqual((status, json.loads(body)["revision_queue"]), (200, []))
        self.app.workers.clear()

        # The worker hands the length to every episode it writes.
        with patch("podcast_automate.studio_worker.run_script", side_effect=episode_run()) as written, \
                patch("podcast_automate.studio_worker.outline_episodes", return_value=unwritten("ep_001", "ep_002")), \
                patch("podcast_automate.studio_worker.next_episode", return_value=None), \
                patch("podcast_automate.studio_worker.express_published"), \
                patch("podcast_automate.studio_worker.series_review_after", return_value={"status": "completed"}):
            perform(self.root, {"action": "episodes", "run_id": "run_outline", "minutes": 35, "text": {}})
        self.assertEqual([(call.kwargs["episode"], call.kwargs["minutes"]) for call in written.call_args_list],
                         [("ep_001", 35), ("ep_002", 35)])
        # A resumed episode of the series carries it on at the length it was written with.
        run = self.root / "runs/run_ep1"
        write_yaml(run / "run_manifest.yaml", RunManifest(run_id="run_ep1", kind="script", project_hash="0" * 64,
                                                          input_hash="d" * 64, status="blocked",
                                                          stages={}).model_dump(mode="json"))
        write_json(run / "script_request.json", {"episode": "ep_001", "require_plan_approval": False, "execution": {}})
        write_json(run / "inputs.json", {"episode_minutes": 35})
        for folder in ("run_ep1", "run_outline"):
            write_json(self.root / "runs" / folder / "series_plan.json", {"episodes": []})
        with patch("podcast_automate.studio_worker.run_script", side_effect=episode_run()) as written, \
                patch("podcast_automate.studio_worker.outline_episodes", return_value=unwritten("ep_001", "ep_002")), \
                patch("podcast_automate.studio_worker.next_episode", return_value=None), \
                patch("podcast_automate.studio_worker.express_published"), \
                patch("podcast_automate.studio_worker.series_review_after", return_value={"status": "completed"}):
            perform(self.root, {"action": "resume", "run_id": "run_ep1", "series": "run_outline", "text": {}})
        self.assertEqual([(call.kwargs.get("run_id"), call.kwargs.get("episode"), call.kwargs.get("minutes"))
                          for call in written.call_args_list], [("run_ep1", None, None), (None, "ep_002", 35)])

    def test_the_home_network_is_served_like_this_computer_only_when_started_for_it(self):
        """2026-09-28: the user steers the Studio from the phone in the home WLAN, with protection only against
        the outside. This computer is always served; the home network only after ``pla studio --lan``; an
        address from the internet never. A device names this computer by the address it connected to, so a
        rebound domain and a foreign page stay refused, and every mutation still needs the session token."""
        from podcast_automate.studio import client_scope
        self.assertEqual([client_scope(a, False) for a in ("127.0.0.1", "::1", "::ffff:127.0.0.1")], ["local"] * 3)
        self.assertIsNone(client_scope("192.168.178.40", False), "without --lan the home network is refused")
        for address in ("192.168.178.40", "10.0.0.5", "172.16.1.1", "169.254.3.3", "fe80::1"):
            self.assertEqual(client_scope(address, True), "lan", address)
        for address in ("8.8.8.8", "100.64.1.1", "2001:4860:4860::8888", "no address"):
            self.assertIsNone(client_scope(address, True), address)
        port = self.server.server_port
        bootstrap = json.loads(self.request("/api/bootstrap")[1])
        self.assertEqual((bootstrap["lan"], bootstrap["client"]), ({"enabled": False, "urls": []}, "local"))
        # The test client always connects from 127.0.0.1, so the phone's scope is patched; the address it
        # connected to is then 127.0.0.1 as well.
        with patch("podcast_automate.studio.client_scope", return_value=None):
            self.assertEqual(self.request("/api/bootstrap")[0], 403)
        here = f"127.0.0.1:{port}"
        with patch("podcast_automate.studio.client_scope", return_value="lan"):
            status, body, _ = self.request("/api/bootstrap", headers={"Host": here})
            self.assertEqual((status, json.loads(body)["client"]), (200, "lan"))
            self.assertEqual(self.request("/api/projects/example", headers={"Host": here, "Origin": f"http://{here}"})[0], 200)
            self.assertEqual(self.request("/api/bootstrap", headers={"Host": f"localhost:{port}"})[0], 403)
            self.assertEqual(self.request("/api/bootstrap", headers={"Host": f"evil.example:{port}"})[0], 403)
            self.assertEqual(self.request("/api/bootstrap", headers={"Host": here, "Origin": "http://evil.example"})[0], 403)
            self.assertEqual(self.request("/api/key", {"key": "secret"}, {"Host": here, "X-Studio-Token": "wrong"})[0], 403)
            self.assertEqual(self.app.key, "")
        self.app.lan = True
        with patch("podcast_automate.studio.lan_addresses", return_value=["192.168.178.75"]):
            self.assertEqual(json.loads(self.request("/api/bootstrap")[1])["lan"],
                             {"enabled": True, "urls": [f"http://192.168.178.75:{port}"]})

    def test_only_the_wlan_start_listens_beyond_this_computer(self):
        from podcast_automate.studio import serve
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.assertFalse(self.app.lan)
        with patch("podcast_automate.studio.StudioServer") as server:
            server.return_value.server_port = 8765
            made = make_server(self.workspace, 8765, lan=True)
        self.assertEqual(server.call_args[0][0], ("0.0.0.0", 8765))
        self.assertEqual((made.studio.lan, made.studio.port), (True, 8765))
        # A Studio already running only here is not silently reused by the WLAN start: it says to quit it first.
        running = json.dumps({"app": "podcast-studio", "workspace": str(self.workspace.resolve()),
                              "lan": {"enabled": False, "urls": []}}).encode("utf-8")
        output = io.StringIO()
        with patch("podcast_automate.studio.urlopen", return_value=io.BytesIO(running)), \
             patch("podcast_automate.studio.make_server") as started, \
             patch("podcast_automate.studio.webbrowser.open") as opened, \
             contextlib.redirect_stdout(output):
            serve(self.workspace, 8765, lan=True)
        started.assert_not_called()
        opened.assert_not_called()
        # The console line is English like the rest of the command line (D-156, since 2026-11-10).
        self.assertIn("only on this computer", output.getvalue())

    def test_stop_after_this_episode_is_a_wish_of_the_running_series_job_only(self):
        """D-207: „Nach dieser Folge anhalten“ names the running job that writes the remaining episodes; it can be taken
        back, is refused for any other job, and a new job starts without it."""
        wish = self.root / "studio/stop_after_episode.json"
        write_json(self.root / "studio/job.json", {"id": "job_series", "action": "episodes", "status": "running"})
        status, body, _ = self.request("/api/projects/example/stop_after", {"enabled": True})
        self.assertEqual((status, json.loads(body)), (200, {"stop_after_episode": True}))
        self.assertEqual(read_json(wish)["job_id"], "job_series")
        view = json.loads(self.request("/api/projects/example")[1])
        self.assertEqual((view["stops_after_episode"], view["stop_after_episode"]), (True, True))
        status, body, _ = self.request("/api/projects/example/stop_after", {"enabled": False})
        self.assertEqual((status, json.loads(body)), (200, {"stop_after_episode": False}))
        self.assertFalse(wish.exists())
        # A resumed episode run of the series goes on with it, so it may be stopped after its episode as well.
        write_json(self.root / "studio/job.json", {"id": "job_resume", "action": "resume", "series": True,
                                                   "status": "running"})
        self.assertEqual(self.request("/api/projects/example/stop_after", {"enabled": True})[0], 200)
        for job in ({"id": "job_one", "action": "episode", "status": "running"},
                    {"id": "job_done", "action": "episodes", "status": "completed"},
                    {"id": "job_research", "action": "research", "status": "running"}):
            with self.subTest(job=job["id"]):
                write_json(self.root / "studio/job.json", job)
                status, body, _ = self.request("/api/projects/example/stop_after", {"enabled": True})
                self.assertNotEqual(status, 200)
                self.assertEqual(json.loads(body)["code"], "no_active_job")
        self.assertEqual(read_json(wish)["job_id"], "job_resume", "a refused wish leaves the one on record")
        write_json(self.root / "studio/job.json", {"id": "job_done", "action": "episodes", "status": "completed"})
        with patch("podcast_automate.studio.subprocess.Popen") as process:
            process.return_value.stdin = io.StringIO()
            process.return_value.stdin.close = Mock()
            process.return_value.poll.return_value = None
            status, body, _ = self.request("/api/projects/example/start", {"action": "check"})
            self.assertEqual(status, 200, body)
        stop_fake_workers(self.app)
        self.assertFalse(wish.exists(), "a new job starts without an earlier job's wish")

    def test_stop_and_stop_after_refuse_a_job_that_started_after_the_click(self):
        """A confirm dialog may stay open while one job ends and the scheduler starts the next: the header's „Anhalten“
        and „Nach dieser Folge anhalten“ name the job they were clicked for (``expected_job_id``) and refuse another
        with 409 job_changed. The wish names the series' outline (review 2026-11-14)."""
        wish = self.root / "studio/stop_after_episode.json"
        write_json(self.root / "studio/job.json", {"id": "job_new", "action": "episodes", "status": "running",
                                                   "outline": "run_outline", "run": {"run_id": "run_ep_003"}})
        for path, data in (("stop", {"expected_job_id": "job_old"}),
                           ("stop_after", {"enabled": True, "expected_job_id": "job_old"})):
            with self.subTest(path=path):
                status, body, _ = self.request(f"/api/projects/example/{path}", data)
                self.assertEqual((status, json.loads(body)["code"]), (409, "job_changed"), body)
        self.assertFalse(wish.exists())
        status, body, _ = self.request("/api/projects/example/stop_after", {"enabled": True, "expected_job_id": "job_new"})
        self.assertEqual(status, 200, body)
        self.assertEqual({key: read_json(wish)[key] for key in ("outline", "run_id", "job_id")},
                         {"outline": "run_outline", "run_id": "run_ep_003", "job_id": "job_new"})
        # Without the field the request acts on the current job, as before.
        self.assertEqual(json.loads(self.request("/api/projects/example/stop", {})[1])["code"], "no_active_job")

    def test_the_studio_serves_its_own_fonts_and_nothing_else_under_fonts(self):
        # The page's CSP takes fonts from the Studio only (D-186): IBM Plex comes from the package.
        status, body, headers = self.request("/fonts/ibm-plex-sans-400.woff2")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "font/woff2")
        self.assertEqual(body[:4], b"wOF2")
        for path in ("/fonts/missing.woff2", "/fonts/../app.js", "/fonts/OFL.txt", "/fonts/IBM.woff2"):
            self.assertNotEqual(self.request(path)[0], 200, path)

    def test_local_page_and_project_are_real_and_mutations_need_csrf_token(self):
        status, body, headers = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn(b"Podcast Studio", body)
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertEqual(self.request("/api/projects/example")[0], 200)
        self.assertEqual(self.request("/api/key", {"key":"secret"}, {"X-Studio-Token":"wrong"})[0], 403)
        self.assertEqual(self.request("/api/bootstrap", headers={"Host":"evil.example"})[0], 403)
        self.assertEqual(self.request("/api/bootstrap", headers={"Origin":"https://evil.example"})[0], 403)
        self.assertEqual(self.request("/api/bootstrap", headers={"Sec-Fetch-Site":"cross-site"})[0], 403)

    def test_media_serves_the_projects_audio_and_nothing_outside_it(self):
        inside, outside = self.root / "exports/ep_001/audio.mp3", self.root.parent / "private.mp3"
        sibling = self.root.parent / "other/exports/audio.mp3"
        for path in (inside, outside, sibling, self.root / "cache/audio/take.mp3"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(path.name.encode())
        self.assertEqual(self.request("/media/example/exports/ep_001/audio.mp3")[:2], (200, b"audio.mp3"))
        # The files exist, are MP3s and are asked for below exports/: only the project's folder keeps them back.
        for path in ("exports/../../private.mp3", "exports/../../other/exports/audio.mp3"):
            with self.subTest(path):
                status, body, _ = self.request("/media/example/" + path)
                self.assertNotEqual(status, 200)
                self.assertEqual(json.loads(body)["code"], "invalid_path")
        for path in ("project.yaml", "exports/../project.yaml", "cache/audio/take.mp3", "exports/missing.mp3"):
            with self.subTest(path):
                self.assertEqual(json.loads(self.request("/media/example/" + path)[1])["code"], "missing_audio")

    def test_progress_read_failure_keeps_last_snapshot_and_does_not_fail_job_api(self):
        run = {"run_id": "run_test", "kind": "script", "status": "running", "stages": {}}
        progress = {"phase": "script", "model_calls": 41, "total_segments": 6, "updated_at": "2026-09-13T20:00:00+00:00"}
        write_json(self.root / "studio/job.json", {"id": "active", "status": "running", "run": run})
        write_json(self.root / "runs/run_test/progress.json", progress)
        worker = Mock()
        worker.poll.return_value = None
        self.app.workers[self.root] = (worker, False)
        with patch("podcast_automate.studio_progress.script_progress", side_effect=PermissionError("temporarily locked")):
            status, body, _ = self.request("/api/projects/example")
        self.assertEqual(status, 200)
        job = json.loads(body)["job"]
        self.assertEqual(job["status"], "running")
        self.assertEqual(job["progress"], progress)

    def test_secret_stays_in_memory_and_out_of_project_files_and_command_line(self):
        self.assertEqual(self.request("/api/key", {"key":"test-secret-key"})[0], 200)
        self.assertNotIn(b"test-secret-key", self.request("/api/bootstrap")[1])
        captured = []
        class Pipe(io.StringIO):
            def close(self):
                captured.append(self.getvalue())
                super().close()
        process = Mock(stdin=Pipe())
        process.poll.return_value = None
        with patch("podcast_automate.studio.subprocess.Popen", return_value=process) as launch:
            status, _, _ = self.request("/api/projects/example/start", {"action":"assistant", "message":"Help me"})
        self.assertEqual(status, 200)
        self.assertIn("test-secret-key", captured[0])
        self.assertNotIn("test-secret-key", str(launch.call_args.args))
        for path in self.root.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"test-secret-key", path.read_bytes())
        self.assertEqual(self.request("/api/projects/example/start", {"action":"research"})[0], 400)

    def test_save_preserves_runtime_and_rejects_stale_configuration(self):
        detail = json.loads(self.request("/api/projects/example")[1])
        changed = detail["config"]
        changed["topic"] = "A better question"
        changed["runtime"]["codex_executable"] = "untrusted-command"
        data = {"config":changed, "config_hash":detail["config_hash"], "text":{"provider":"codex_cli"}}
        self.assertEqual(self.request("/api/projects/example/save", data)[0], 200)
        saved = read_yaml(self.root / "project.yaml")
        self.assertEqual(saved["topic"], "A better question")
        self.assertEqual(saved["runtime"]["codex_executable"], "codex")
        self.assertEqual(self.request("/api/projects/example/save", data)[0], 400)

    def test_model_selection_roundtrips_and_invalid_effort_never_changes_saved_settings(self):
        bootstrap = json.loads(self.request("/api/bootstrap")[1])
        self.assertTrue(bootstrap["capabilities"]["text_reasoning_selection"])
        self.assertLessEqual({"gpt-6.3-astra", "gpt-6-astra"}, set(bootstrap["text_catalog"]["codex_models"]))
        detail = json.loads(self.request("/api/projects/example")[1])
        data = {"config": detail["config"], "config_hash": detail["config_hash"],
                "text": {"provider": "codex_cli", "model": "gpt-6-astra", "reasoning_effort": "xhigh"}}
        self.assertEqual(self.request("/api/projects/example/save", data)[0], 200)
        saved = json.loads(self.request("/api/projects/example")[1])
        self.assertEqual(saved["text"]["reasoning_effort"], "xhigh")
        self.assertEqual(saved["text"]["model"], "gpt-6-astra")
        self.assertEqual(saved["config_hash"], detail["config_hash"])
        before = (self.root / "studio/text.json").read_bytes()
        data["text"]["reasoning_effort"] = "invalid"
        self.assertEqual(self.request("/api/projects/example/save", data)[0], 400)
        self.assertEqual(before, (self.root / "studio/text.json").read_bytes())

    def test_job_displays_its_saved_choice_instead_of_later_project_choices(self):
        run = {"run_id": "run_test", "kind": "script", "status": "pending", "stages": {}}
        selected = {"provider": "codex_cli", "model": "gpt-5.6-sol", "reasoning_effort": "high"}
        write_json(self.root / "studio/job.json", {"id": "saved", "status": "pending", "run": run})
        write_json(self.root / "runs/run_test/script_request.json", {"text_generation": selected})
        write_json(self.root / "studio/text.json", {"provider": "codex_cli", "model": "gpt-6-astra", "reasoning_effort": "xhigh"})
        detail = json.loads(self.request("/api/projects/example")[1])
        self.assertEqual(detail["job"]["text_generation"], selected)
        self.assertEqual(detail["text"]["model"], "gpt-6-astra")

    def test_unpublished_script_is_readable_but_cannot_be_submitted_for_audio(self):
        run = {"run_id": "run_test", "kind": "script", "status": "running", "stages": {"writing": {"status": "running"}}}
        work = self.root / "runs/run_test"
        write_json(self.root / "studio/job.json", {"id": "active", "status": "running", "run": run})
        write_json(work / "series_plan.json", example_plan().model_dump())
        write_json(work / "script_request.json", {"episode": None})
        write_json(work / "drafts/ep_001.json", example_script().model_dump())
        write_json(work / "drafts/ep_001.checkpoint.json", {"sha256": file_hash(work / "drafts/ep_001.json")})
        worker = Mock()
        worker.poll.return_value = None
        self.app.workers[self.root] = (worker, False)
        detail = json.loads(self.request("/api/projects/example")[1])
        self.assertEqual(detail["episodes"], [])
        self.assertEqual(detail["script_previews"][0]["state"], "draft")
        self.assertEqual(detail["job"]["progress"]["script_previews"], detail["script_previews"])
        # Even after an interruption, a preview has no publish record or audio approval.
        worker.poll.return_value = 0
        with patch("podcast_automate.studio.subprocess.Popen") as launch:
            status, _, _ = self.request("/api/projects/example/start", {"action": "audio", "episode": "ep_001",
                "approve_audio": True, "script_hash": detail["script_previews"][0]["hash"]})
        self.assertEqual(status, 400)
        launch.assert_not_called()
        self.assertFalse((self.root / "episodes/ep_001/script.yaml").exists())

    def test_published_episodes_expose_the_recorded_review_caveats(self):
        self.publish_episode()
        write_yaml(self.root / "reports/script_quality.yaml", {"episodes": {"ep_001": {
            "model_review": {"limitations": ["Eine Modellprüfung kann Fehler übersehen.", ""]},
            "teaching_review": {"review": {"limitations": ["Kein echtes Lernen gemessen."]},
                                "editorial": {"limitations": []}},
            "dialogue_polish": {"review": {"limitations": ["Kein Hörtest."]}},
            "dismissed_gaps": [{"stage": "teaching_review", "objective_id": "goal_one",
                                "gap": "Wie wird trainiert?", "reason": "Für das Lernziel nicht nötig.",
                                "extra": "wird nicht durchgereicht"}],
            "advisories": [{"code": "long_cold_open", "count": 157, "detail": "157 Wörter.",
                            "segment_ids": ["seg_001"]}]}}})
        notes = json.loads(self.request("/api/projects/example")[1])["episodes"][0]["review_notes"]
        self.assertEqual(notes["script_review"], ["Eine Modellprüfung kann Fehler übersehen."])
        self.assertEqual(notes["teaching_review"], ["Kein echtes Lernen gemessen."])
        self.assertEqual(notes["dialogue_polish"], ["Kein Hörtest."])
        self.assertNotIn("editorial_review", notes)
        self.assertEqual(notes["dismissed_gaps"], [{"stage": "teaching_review", "objective_id": "goal_one",
            "gap": "Wie wird trainiert?", "reason": "Für das Lernziel nicht nötig."}])
        self.assertEqual(notes["advisories"][0]["code"], "long_cold_open")

    def test_a_spoken_override_is_saved_per_segment_and_rejects_anything_unknown(self):
        self.publish_episode()
        write_yaml(self.root / "episodes/ep_001/audio_review.yaml", {"audio_approved": True})
        status, body, _ = self.request("/api/projects/example/spoken_override",
                                       {"episode": "ep_001", "segment_id": "seg_002", "spoken": "  Anders gesprochen.  "})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["spoken_overrides"], {"seg_002": "Anders gesprochen."})
        decision = read_yaml(self.root / "episodes/ep_001/audio_review.yaml")
        self.assertEqual(decision["spoken_overrides"], {"seg_002": "Anders gesprochen."})
        self.assertTrue(decision["audio_approved"])
        for payload in ({"episode": "../etc", "segment_id": "seg_002", "spoken": "x"},
                        {"episode": "ep_001", "segment_id": "seg_999", "spoken": "x"},
                        {"episode": "ep_404", "segment_id": "seg_002", "spoken": "x"},
                        {"episode": "ep_001", "segment_id": "seg_002", "spoken": "x" * 4001}):
            with self.subTest(payload=payload):
                self.assertEqual(self.request("/api/projects/example/spoken_override", payload)[0], 400)
        empty = self.request("/api/projects/example/spoken_override",
                             {"episode": "ep_001", "segment_id": "seg_002", "spoken": "   "})
        self.assertEqual(json.loads(empty[1])["spoken_overrides"], {})

    def test_a_spoken_override_reaches_the_reading_view_and_never_carries_a_key(self):
        self.publish_episode()
        self.assertEqual(self.request("/api/key", {"key": "sk-or-test-secret-key"})[0], 200)
        write_json(self.root / "studio/spoken_forms.json", {"schema_version": "1.0",
                   "entries": [{"written": "model", "spoken": "Modell"}, {"written": "H800", "spoken": "H achthundert"}]})
        write_yaml(self.root / "episodes/ep_001/audio_review.yaml",
                   {"audio_approved": True, "spoken_overrides": {"seg_001": "So gesprochen."}})
        detail = json.loads(self.request("/api/projects/example")[1])
        self.assertEqual(detail["episodes"][0]["spoken_overrides"], {"seg_001": "So gesprochen."})
        self.assertFalse(detail["episodes"][0]["human_listening_reviewed"])
        self.assertEqual([row["written"] for row in detail["spoken_forms"]["entries"]], ["model", "H800"])
        self.assertNotIn("sk-or-", json.dumps(detail))

    def test_the_pronunciation_report_is_computed_before_any_audio_run(self):
        script = example_script().model_copy(deep=True)
        script.segments[0].text = "Wir rechnen auf H800 mit 2048 Positionen und der KL-Abweichung."
        write_yaml(self.root / "episodes/ep_001/script.yaml", script.model_dump())
        (self.root / "episodes/ep_001/script.md").write_text("# " + script.title, encoding="utf-8")
        write_json(self.root / "studio/spoken_forms.json", {"schema_version": "1.0",
                   "entries": [{"written": "KL", "spoken": "Kullback-Leibler"}]})
        write_yaml(self.root / "episodes/ep_001/audio_review.yaml", {"spoken_overrides": {"seg_002": "Anders."}})
        episode = json.loads(self.request("/api/projects/example")[1])["episodes"][0]
        self.assertEqual(episode["audio"], [])
        report = episode["pronunciation"]
        self.assertEqual([row["token"] for row in report["flagged"]["versions"]], ["H800"])
        self.assertEqual([row["token"] for row in report["flagged"]["numbers"]], ["2048"])
        self.assertNotIn("abbreviations", report["flagged"])  # the table entry resolved "KL"
        self.assertEqual(report["applied"], {"KL": 1})
        self.assertEqual(report["overrides"], ["seg_002"])
        self.assertFalse(report["human_pronunciation_reviewed"])

    def test_tags_read_with_the_script_are_shown_and_bind_the_gemini_approval(self):
        """The expression belongs in the script check (2026-09-29): the page shows the placed tags per episode, and
        an approval carries the hash of the tags read; tags placed anew afterwards are refused until read."""
        from podcast_automate.expression import EXPRESSION_VERSION
        self.publish_episode()
        folder = self.root / "episodes/ep_001"
        audio = AudioChoice(provider="openrouter_gemini_tts", voices={"host_a": "Sadaltager", "host_b": "Aoede"})
        write_json(self.root / "studio/audio.json", audio.model_dump())
        write_json(folder / "expression.json", {"version": EXPRESSION_VERSION, "script_sha256": file_hash(folder / "script.yaml"),
                                                "segments": {"seg_001": "<breath> What does this model compare?"}})
        episode = json.loads(self.request("/api/projects/example")[1])["episodes"][0]
        self.assertEqual((episode["expression"]["tags"], episode["expression"]["hash"]), (1, file_hash(folder / "expression.json")))
        expressive = AudioChoice(**{**audio.model_dump(), "expression": True})
        data = {"action": "audio", "episode": "ep_001", "approve_audio": True,
                "script_hash": file_hash(folder / "script.yaml"), "readable_hash": file_hash(folder / "script.md"),
                "config_hash": project_hash(self.config), "audio_hash": digest(expressive.model_dump()), "expression_hash": ""}
        self.app.key = "test-key"
        with patch("podcast_automate.studio.subprocess.Popen") as process:
            status, body, _ = self.request("/api/projects/example/start", data)
            self.assertEqual((status, json.loads(body)["code"]), (400, "script_edited"))
            process.return_value.stdin = io.StringIO()
            process.return_value.stdin.close = Mock()
            process.return_value.poll.return_value = None
            status, body, _ = self.request("/api/projects/example/start", {**data, "expression_hash": episode["expression"]["hash"]})
            self.assertEqual(status, 200, body)
            self.assertEqual(json.loads(process.return_value.stdin.getvalue())["expression_hash"], episode["expression"]["hash"])
        # Placing tags is its own job, for named episodes with a published script or for all of them.
        self.assertEqual(self.request("/api/projects/example/start", {"action": "expression", "episodes": ["ep_404"]})[0], 400)

    def test_a_re_render_starts_on_the_saved_approval_and_is_refused_without_one(self):
        self.publish_episode()
        folder = self.root / "episodes/ep_001"
        audio = AudioChoice(voices=self.config.voice_profile)
        data = {"action": "audio", "episode": "ep_001", "rerender": True, "approve_audio": False,
                "script_hash": file_hash(folder / "script.yaml"), "readable_hash": file_hash(folder / "script.md"),
                "config_hash": project_hash(self.config), "audio_hash": digest(audio.model_dump())}
        with patch("podcast_automate.studio.subprocess.Popen") as process:
            status, body, _ = self.request("/api/projects/example/start", data)
            self.assertEqual((status, json.loads(body)["code"]), (400, "audio_approval_required"))
            # An approval of another script hash or of other voices does not count.
            write_yaml(folder / "audio_review.yaml", {"audio_approved": True, "scripts": {"ep_001": "older"},
                                                      "audio_generation": audio_generation_record(audio)})
            self.assertEqual(json.loads(self.request("/api/projects/example/start", data)[1])["code"], "audio_approval_required")
            write_yaml(folder / "audio_review.yaml", {"audio_approved": True, "scripts": {"ep_001": data["script_hash"]},
                "audio_generation": {"provider": "qwen3_local", "voices": {"host_a": "Ryan", "host_b": "Serena"}}})
            self.assertEqual(json.loads(self.request("/api/projects/example/start", data)[1])["code"], "audio_approval_required")
            process.assert_not_called()
            # The decision the pipeline writes: approved, this script, these voices, no pause policy.
            write_yaml(folder / "audio_review.yaml", {"audio_approved": True, "scripts": {"ep_001": data["script_hash"]},
                                                      "audio_generation": audio_generation_record(audio)})
            process.return_value.stdin = io.StringIO()
            process.return_value.stdin.close = Mock()
            process.return_value.poll.return_value = None
            status, body, _ = self.request("/api/projects/example/start", data)
            self.assertEqual(status, 200)
            payload = json.loads(process.return_value.stdin.getvalue())
        self.assertEqual(json.loads(body)["status"], "running")
        self.assertEqual((payload["action"], payload["rerender"], payload["episode"]), ("audio", True, "ep_001"))
        self.assertEqual((payload["script_hash"], payload["audio_settings"]), (data["script_hash"], audio.model_dump()))

    def test_host_names_are_saved_through_the_settings_route_and_shown_in_detail(self):
        detail = json.loads(self.request("/api/projects/example")[1])
        self.assertIsNone(detail["config"]["host_names"])
        self.assertEqual(detail["host_labels"], {"host_a": "Host A", "host_b": "Host B"})
        data = {"config": {**detail["config"], "host_names": {"host_a": "Mara", "host_b": "Jonas"}},
                "config_hash": detail["config_hash"], "text": detail["text"]}
        self.assertEqual(self.request("/api/projects/example/save", data)[0], 200)
        saved = json.loads(self.request("/api/projects/example")[1])
        self.assertEqual(saved["config"]["host_names"], {"host_a": "Mara", "host_b": "Jonas"})
        self.assertEqual(saved["host_labels"], {"host_a": "Mara", "host_b": "Jonas"})
        self.assertNotEqual(saved["config_hash"], detail["config_hash"])
        self.assertEqual(read_yaml(self.root / "project.yaml")["host_names"], {"host_a": "Mara", "host_b": "Jonas"})
        # Half a pair is rejected by the brief itself; both empty means unset, and the hash is back.
        half = {"config": {**saved["config"], "host_names": {"host_a": "Mara", "host_b": ""}},
                "config_hash": saved["config_hash"], "text": saved["text"]}
        self.assertEqual(self.request("/api/projects/example/save", half)[0], 400)
        cleared = {"config": {**saved["config"], "host_names": None}, "config_hash": saved["config_hash"], "text": saved["text"]}
        self.assertEqual(self.request("/api/projects/example/save", cleared)[0], 200)
        final = json.loads(self.request("/api/projects/example")[1])
        self.assertIsNone(final["config"]["host_names"])
        self.assertEqual(final["config_hash"], detail["config_hash"])

    def test_a_spoken_form_of_a_sentence_a_revision_changed_is_shown_for_checking_and_not_spoken(self):
        """Review 2026-12-23: a revision keeps the segments' ids, so a form set for the old sentence was read aloud in
        place of the new one, unseen."""
        self.publish_episode()
        script = example_script()
        route = "/api/projects/example/spoken_override"
        self.request(route, {"episode": "ep_001", "segment_id": "seg_001", "spoken": "Erste Form."})
        self.request(route, {"episode": "ep_001", "segment_id": "seg_002", "spoken": "Zweite Form."})
        old = script.segments[0].text
        segments = [segment.model_copy(update={"text": "Ein neuer Satz."}) if segment.segment_id == "seg_001" else segment
                    for segment in script.segments]
        write_yaml(self.root / "episodes/ep_001/script.yaml", script.model_copy(update={"segments": segments}).model_dump())
        row = json.loads(self.request("/api/projects/example")[1])["episodes"][0]
        self.assertEqual(row["spoken_overrides"], {"seg_002": "Zweite Form."})
        self.assertEqual(row["spoken_stale"], {"seg_001": {"spoken": "Erste Form.", "text": old}})
        # Set again for the new sentence, it fits; an empty form removes one, also of a segment that is gone.
        body = json.loads(self.request(route, {"episode": "ep_001", "segment_id": "seg_001", "spoken": "Neue Form."})[1])
        self.assertEqual((body["spoken_overrides"]["seg_001"], body["spoken_stale"]), ("Neue Form.", {}))
        write_yaml(self.root / "episodes/ep_001/script.yaml", script.model_copy(update={"segments": segments[1:]}).model_dump())
        row = json.loads(self.request("/api/projects/example")[1])["episodes"][0]
        self.assertEqual(list(row["spoken_stale"]), ["seg_001"])
        status, body, _ = self.request(route, {"episode": "ep_001", "segment_id": "seg_001", "spoken": ""})
        self.assertEqual((status, json.loads(body)["spoken_stale"]), (200, {}))
        self.assertEqual(self.request(route, {"episode": "ep_001", "segment_id": "seg_001", "spoken": "x"})[0], 400)

    def test_an_override_equal_to_what_the_table_produces_is_not_stored(self):
        self.publish_episode()
        write_json(self.root / "studio/spoken_forms.json", {"schema_version": "1.0",
                   "entries": [{"written": "model", "spoken": "Modell"}]})
        write_yaml(self.root / "episodes/ep_001/audio_review.yaml",
                   {"audio_approved": True, "spoken_overrides": {"seg_001": "Alt."}})
        applied = self.request("/api/projects/example/spoken_override",
                               {"episode": "ep_001", "segment_id": "seg_001", "spoken": "What does this Modell compare?"})
        self.assertEqual(json.loads(applied[1])["spoken_overrides"], {})
        real = self.request("/api/projects/example/spoken_override",
                            {"episode": "ep_001", "segment_id": "seg_001", "spoken": "What does this model compare?"})
        self.assertEqual(json.loads(real[1])["spoken_overrides"], {"seg_001": "What does this model compare?"})

    def test_a_save_without_the_table_leaves_the_table_file_alone(self):
        detail = json.loads(self.request("/api/projects/example")[1])
        data = {"config": detail["config"], "config_hash": detail["config_hash"], "text": detail["text"],
                "style_notes": "Kurz.", "style_notes_hash": detail["style_notes_hash"]}
        self.assertEqual(self.request("/api/projects/example/save", data)[0], 200)
        self.assertFalse((self.root / "studio/spoken_forms.json").exists())
        write_json(self.root / "studio/spoken_forms.json", {"schema_version": "1.0",
                   "entries": [{"written": "H800", "spoken": "H achthundert"}]})
        before = (self.root / "studio/spoken_forms.json").read_bytes()
        detail = json.loads(self.request("/api/projects/example")[1])
        data = {"config": detail["config"], "config_hash": detail["config_hash"], "text": detail["text"]}
        self.assertEqual(self.request("/api/projects/example/save", data)[0], 200)
        self.assertEqual((self.root / "studio/spoken_forms.json").read_bytes(), before)

    def test_the_spoken_form_table_is_saved_only_against_its_own_hash(self):
        detail = json.loads(self.request("/api/projects/example")[1])
        self.assertEqual(detail["spoken_forms"], {"schema_version": "1.0", "entries": []})
        data = {"config": detail["config"], "config_hash": detail["config_hash"], "text": detail["text"],
                "spoken_forms": {"schema_version": "1.0", "entries": [{"written": "H800", "spoken": "H achthundert"}]},
                "spoken_forms_hash": detail["spoken_forms_hash"]}
        self.assertEqual(self.request("/api/projects/example/save", data)[0], 200)
        saved = json.loads(self.request("/api/projects/example")[1])
        self.assertEqual(saved["spoken_forms"]["entries"], [{"written": "H800", "spoken": "H achthundert"}])
        self.assertEqual(self.request("/api/projects/example/save", data)[0], 400)

    def test_the_listening_review_is_only_ever_set_by_a_person(self):
        self.publish_episode()
        write_yaml(self.root / "episodes/ep_001/audio_review.yaml", {"audio_approved": True})
        self.assertEqual(self.request("/api/projects/example/listening_review",
                                      {"episode": "ep_001", "reviewed": "yes", "note": ""})[0], 400)
        status, body, _ = self.request("/api/projects/example/listening_review",
                                       {"episode": "ep_001", "reviewed": True, "note": " Kapitel 2 war dicht. "})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["human_listening_reviewed"])
        decision = read_yaml(self.root / "episodes/ep_001/audio_review.yaml")
        self.assertTrue(decision["human_listening_reviewed"])
        self.assertEqual(decision["listening_note"], "Kapitel 2 war dicht.")

    def test_decisions_are_written_while_another_episode_is_recorded_but_not_while_their_own_is(self):
        """2026-10-02: the exclusive project lock refused every listening review and spoken form while a Gemini
        recording held the project's shared lock."""
        self.publish_episode()
        self.publish_episode("ep_002")
        write_yaml(self.root / "episodes/ep_001/audio_review.yaml", {"audio_approved": True})
        with project_lock(self.root, shared=True), file_lock(self.root / "episodes/ep_002/.audio.lock"):
            self.assertEqual(self.request("/api/projects/example/listening_review",
                                          {"episode": "ep_001", "reviewed": True, "note": "Gut."})[0], 200)
            self.assertEqual(self.request("/api/projects/example/spoken_override",
                                          {"episode": "ep_001", "segment_id": "seg_002", "spoken": "Anders."})[0], 200)
        decision = read_yaml(self.root / "episodes/ep_001/audio_review.yaml")
        self.assertEqual((decision["listening_note"], decision["spoken_overrides"]), ("Gut.", {"seg_002": "Anders."}))
        with project_lock(self.root, shared=True), file_lock(self.root / "episodes/ep_001/.audio.lock"):
            status, body, _ = self.request("/api/projects/example/listening_review",
                                           {"episode": "ep_001", "reviewed": False, "note": ""})
        self.assertEqual((status, json.loads(body)["code"]), (400, "episode_busy"))
        self.assertTrue(read_yaml(self.root / "episodes/ep_001/audio_review.yaml")["human_listening_reviewed"])

    def test_local_sources_outside_the_project_come_only_from_disk(self):
        """2026-10-02: in LAN mode any device in the home network could point a research run at any file on this
        computer through the brief's local sources."""
        from podcast_automate.storage import load_project
        saved_elsewhere = str(self.workspace / "notes" / "eigene.txt")
        config = load_project(self.root)
        config.local_sources = [saved_elsewhere]
        write_yaml(self.root / "project.yaml", config.model_dump(mode="json"))
        detail = json.loads(self.request("/api/projects/example")[1])
        upload = "inputs/uploads/" + "a" * 64 + ".txt"
        foreign = [str(self.workspace / "secret.txt"), "../other/project.yaml", "inputs/../../escape.txt"]
        data = {"config": {**detail["config"], "local_sources": [saved_elsewhere, *foreign, upload]},
                "config_hash": detail["config_hash"], "text": detail["text"]}
        self.assertEqual(self.request("/api/projects/example/save", data)[0], 200)
        self.assertEqual(read_yaml(self.root / "project.yaml")["local_sources"], [saved_elsewhere, upload])
        # A save of the unchanged list keeps it, and the brief's hash with it.
        detail = json.loads(self.request("/api/projects/example")[1])
        self.assertEqual(self.request("/api/projects/example/save", {"config": detail["config"],
                         "config_hash": detail["config_hash"], "text": detail["text"]})[0], 200)
        self.assertEqual(json.loads(self.request("/api/projects/example")[1])["config_hash"], detail["config_hash"])
        # A new project takes no path outside itself from the browser.
        brief = {**self.config.model_dump(mode="json"), "topic": "Neu", "local_sources": [*foreign, upload]}
        status, body, _ = self.request("/api/projects", {"config": brief, "text": {}})
        self.assertEqual(status, 200, body)
        created = self.workspace / "projects" / json.loads(body)["id"]
        self.assertEqual(read_yaml(created / "project.yaml")["local_sources"], [upload])

    def test_a_gemini_re_render_is_bound_to_the_tags_on_the_readers_page(self):
        """2026-10-02: after "Ausdruck neu setzen" a re-render spoke tags nobody had read."""
        from podcast_automate.expression import EXPRESSION_VERSION
        self.publish_episode()
        folder = self.root / "episodes/ep_001"
        audio = AudioChoice(provider="openrouter_gemini_tts", voices={"host_a": "Sadaltager", "host_b": "Aoede"},
                            expression=True)
        write_json(self.root / "studio/audio.json", audio.model_dump())
        script_hash = file_hash(folder / "script.yaml")
        write_json(folder / "expression.json", {"version": EXPRESSION_VERSION, "script_sha256": script_hash,
                                                "segments": {"seg_001": "<breath> What does this model compare?"}})
        write_yaml(folder / "audio_review.yaml", {"audio_approved": True, "scripts": {"ep_001": script_hash},
                                                  "audio_generation": audio_generation_record(audio)})
        self.app.key = "test-key"
        data = {"action": "audio", "episode": "ep_001", "rerender": True, "script_hash": script_hash,
                "readable_hash": file_hash(folder / "script.md"), "config_hash": project_hash(self.config),
                "audio_hash": digest(audio.model_dump())}
        with patch("podcast_automate.studio.subprocess.Popen") as process:
            process.return_value.stdin = io.StringIO()
            process.return_value.stdin.close = Mock()
            process.return_value.poll.return_value = None
            status, body, _ = self.request("/api/projects/example/start", data)
            self.assertEqual((status, json.loads(body)["code"]), (400, "script_edited"))
            process.assert_not_called()
            status, body, _ = self.request("/api/projects/example/start",
                                           {**data, "expression_hash": file_hash(folder / "expression.json")})
            self.assertEqual(status, 200, body)
            self.assertEqual(json.loads(process.return_value.stdin.getvalue())["expression_hash"],
                             file_hash(folder / "expression.json"))

    def test_the_queue_says_when_a_recording_waits_for_the_key_and_each_episode_names_its_speech_size(self):
        # The queue waits for the key of the project's route (2026-10-06); a queued recording is a Gemini one.
        write_json(self.root / "studio/audio.json",
                   AudioChoice(provider="openrouter_gemini_tts", voices={"host_a": "Sadaltager", "host_b": "Aoede"}).model_dump())
        self.publish_episode()
        write_json(self.root / "studio/audio_queue.json", [{"episode": "ep_001", "queued_at": "2026-10-01T10:00:00+00:00",
                                                           "data": {}}])
        write_yaml(self.root / "episodes/ep_001/audio_review.yaml", {"spoken_overrides": {"seg_001": "Kurz."}})
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": ""}):
            # After a restart the key is gone; the queue says so instead of waiting for a place (2026-10-02).
            self.assertEqual(json.loads(self.request("/api/projects/example")[1])["audio_queue"][0]["waiting"], "key")
            self.app.key = "test-key"
            detail = json.loads(self.request("/api/projects/example")[1])
        self.assertEqual(detail["audio_queue"][0]["waiting"], "place")
        script = example_script()
        expected = len("Kurz.") + sum(len(segment.text) for segment in script.segments[1:])
        speech = detail["episodes"][0]["speech"]
        self.assertEqual(speech, {"characters": expected, "minutes": detail["episodes"][0]["metrics"]["estimated_minutes"]})

    def test_the_overview_reads_cards_and_the_page_keeps_derived_values_while_their_files_are_unchanged(self):
        """2026-10-02: each overview poll built every project's page: the 16 MB question state, the 12-16 MB
        inputs.json hashed for the outline, every script; about 65 MB and 0.6 s with the mutex held."""
        self.publish_episode()
        work = self.root / "runs/run_o"
        for name in ("series_plan.json", "knowledge_model.json", "inputs.json", "script_request.json"):
            write_json(work / name, {"episodes": [{"episode_id": "ep_001"}, {"episode_id": "ep_002"}]} if name == "series_plan.json" else {"name": name})
        write_yaml(work / "run_manifest.yaml", RunManifest(run_id="run_o", kind="script", project_hash="0" * 64, input_hash="c" * 64,
                                                           stages={"planning": StageRecord(status="completed")}).model_dump(mode="json"))
        write_json(self.root / "studio/outline.json", {"run_id": "run_o"})
        with patch.object(self.app, "detail", side_effect=AssertionError("the overview builds no project page")):
            status, body, _ = self.request("/api/projects")
        self.assertEqual(status, 200, body)
        card = json.loads(body)["projects"][0]
        self.assertEqual((card["id"], card["has_outline"], card["episode_count"], card["script_count"]), ("example", True, 2, 1))
        self.assertEqual(card["episodes"][0]["episode_id"], "ep_001")
        with patch("podcast_automate.studio.outline_hash", wraps=outline_hash) as hashed, \
                patch("podcast_automate.studio.sample_inventory", return_value={}) as samples:
            first = json.loads(self.request("/api/projects/example")[1])
            second = json.loads(self.request("/api/projects/example")[1])
            self.assertEqual(hashed.call_count, 1)
            self.assertEqual(first["outline"]["hash"], second["outline"]["hash"])
            write_json(work / "inputs.json", {"name": "changed"})
            third = json.loads(self.request("/api/projects/example")[1])
            self.assertEqual(hashed.call_count, 2)
            self.assertNotEqual(third["outline"]["hash"], first["outline"]["hash"])
            self.assertEqual(third["outline"]["hash"], outline_hash(work))
            self.assertLessEqual(samples.call_count, 1)

    def test_a_draft_being_redone_or_stopped_is_no_outline_to_show_revise_or_approve(self):
        """2026-10-02: a revision stopped at the output limit kept the plan it replaced on the page as the outline;
        its revise button then stopped at once (invalid_plan) and offered the same button again."""
        work = self.root / "runs/run_o"
        write_json(work / "series_plan.json", example_plan().model_dump())
        for name in ("knowledge_model.json", "inputs.json", "script_request.json"):
            write_json(work / name, {"name": name})
        write_json(self.root / "studio/outline.json", {"run_id": "run_o"})

        def planning(record):
            write_yaml(work / "run_manifest.yaml", RunManifest(run_id="run_o", kind="script", project_hash="0" * 64,
                       input_hash="c" * 64, stages={"planning": record}).model_dump(mode="json"))
        planning(StageRecord(status="blocked", attempts=2, error=Failure(code="claude_output_limit", message="Zu lang.")))
        self.assertIsNone(json.loads(self.request("/api/projects/example")[1])["outline"])
        self.assertFalse(json.loads(self.request("/api/projects")[1])["projects"][0]["has_outline"])
        for action in ("replan", "script"):
            status, body, _ = self.request("/api/projects/example/start", {"action": action, "message": "Kürzer.", "plan_hash": "x"})
            self.assertEqual((status, json.loads(body)["code"]), (400, "plan_required"))
        self.assertFalse((self.root / "studio/job.json").exists())
        planning(StageRecord(status="running", attempts=3))
        self.assertIsNone(json.loads(self.request("/api/projects/example")[1])["outline"])
        planning(StageRecord(status="completed", attempts=3))
        self.assertEqual(json.loads(self.request("/api/projects/example")[1])["outline"]["run_id"], "run_o")
        self.assertTrue(json.loads(self.request("/api/projects")[1])["projects"][0]["has_outline"])

    def test_an_episode_without_a_quality_report_carries_no_notes(self):
        self.publish_episode()
        detail = json.loads(self.request("/api/projects/example")[1])
        self.assertEqual(detail["episodes"][0]["review_notes"], {})

    def test_bad_model_does_not_leave_a_half_created_project(self):
        data = {"config":self.config.model_dump(), "text":{"provider":"openrouter", "model":None}}
        self.assertEqual(self.request("/api/projects", data)[0], 400)
        self.assertEqual(len(list((self.workspace / "projects").glob("*/project.yaml"))), 1)

    def test_a_proposal_sets_the_series_goal_and_recency_and_zero_removes_the_rule(self):
        def apply(**fields):
            proposal = BriefProposal(message="So?", topic="A test project", central_question="Why?", prior_knowledge="",
                                     depth_request="Deep", focus_questions=[], excluded_topics=[], **fields)
            chat = read_json(self.root / "studio/chat.json", []) if (self.root / "studio/chat.json").exists() else []
            write_json(self.root / "studio/chat.json", [*chat, {"role": "assistant", **proposal.model_dump()}])
            detail = self.app.detail("example")
            self.assertFalse(detail["proposal_applied"])
            self.app.apply_proposal("example", {key: detail[key] for key in
                                                ("proposal_hash", "config_hash", "audio_hash", "execution_hash")})
            return read_yaml(self.root / "project.yaml")
        saved = apply(series_goal={"understand": 1, "evaluate": 1, "apply": 3}, recency_months=6)
        self.assertEqual((saved["series_goal"], saved["recency_months"]), ({"understand": 1, "evaluate": 1, "apply": 3}, 6))
        # Unset in a later proposal keeps both; recency 0 removes the rule, the goal stays.
        self.assertEqual(apply()["recency_months"], 6)
        saved = apply(recency_months=0)
        self.assertNotIn("recency_months", saved)
        self.assertEqual(saved["series_goal"]["apply"], 3)

    def test_a_new_german_project_asks_jev_by_default_and_an_english_one_does_not(self):
        for language, expected in (("de-DE", (True, True)), ("en-US", (False, False))):
            config = self.config.model_copy(update={"topic": f"Neues Thema {language}", "language": language})
            status, body, _ = self.request("/api/projects", {"config": config.model_dump(mode="json")})
            self.assertEqual(status, 200, body)
            detail = json.loads(self.request("/api/projects/" + json.loads(body)["id"])[1])
            self.assertEqual((detail["jev_probe"], detail["jev_default"]), expected, language)
        # The user's switch replaces the default, in both directions.
        project = json.loads(body)["id"]
        self.request(f"/api/projects/{project}/jev_probe", {"enabled": True})
        self.assertEqual(json.loads(self.request("/api/projects/" + project)[1])["jev_default"], False)

    def test_a_trial_starts_without_a_topic_of_its_own_and_the_page_learns_its_limits_from_the_server(self):
        """D-157: the new-project page offers a trial. An empty topic is allowed only for one (the server takes the sample
        topic of the brief's language), and the page names a trial's limits from /api/bootstrap, not numbers of its own."""
        from podcast_automate.trial import TRIAL_TOPICS, trial_facts
        self.assertEqual(json.loads(self.request("/api/bootstrap")[1])["trial"], trial_facts())
        brief = {**self.config.model_dump(mode="json"), "topic": "", "central_question": ""}
        status, body, _ = self.request("/api/projects", {"config": brief})
        self.assertEqual(status, 400, "only a trial goes without a topic")
        status, body, _ = self.request("/api/projects", {"config": brief, "trial": True})
        self.assertEqual(status, 200, body)
        project = json.loads(body)["id"]
        saved = read_yaml(self.workspace / "projects" / project / "project.yaml")
        self.assertEqual((saved["topic"], saved["central_question"], saved["trial"]),
                         (TRIAL_TOPICS["de-DE"], TRIAL_TOPICS["de-DE"], True))
        cards = {row["id"]: row for row in json.loads(self.request("/api/projects")[1])["projects"]}
        self.assertEqual((cards[project]["trial"], cards["example"]["trial"]), (True, False))
        # A trial with a topic of its own keeps it.
        status, body, _ = self.request("/api/projects", {"config": {**brief, "topic": "Wie zeigt ein Kompass nach Norden?"},
                                                         "trial": True})
        self.assertEqual(status, 200, body)
        saved = read_yaml(self.workspace / "projects" / json.loads(body)["id"] / "project.yaml")
        self.assertEqual((saved["topic"], saved["trial"]), ("Wie zeigt ein Kompass nach Norden?", True))

    def test_every_recording_and_the_zip_carry_their_download_names_in_the_content_language(self):
        """D-153: the page built German download names itself; the server sends each recording's name and the ZIP's in
        the podcast's content language, on the project page, its light status and the overview card."""
        from podcast_automate.downloads import download_names
        folder = self.root / "episodes/ep_001"
        write_yaml(folder / "script.yaml", example_script().model_dump())
        (folder / "script.md").write_text("Script", encoding="utf-8")
        path = self.root / "exports/ep_001/run_test/audio.mp3"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"0123456789")
        write_json(folder / "audio_latest.json", {"script_sha256": file_hash(folder / "script.yaml"),
            "voices": self.config.voice_profile, "parts": [{"audio": "exports/ep_001/run_test/audio.mp3"}]})
        names = download_names(self.root)
        detail = json.loads(self.request("/api/projects/example")[1])
        self.assertEqual(detail["episodes"][0]["download_names"], [names["files"]["exports/ep_001/run_test/audio.mp3"]])
        self.assertTrue(detail["episodes"][0]["download_names"][0].startswith("A test project - Folge 01 - "))
        self.assertEqual(detail["download_zip"], names["zip"])
        self.assertTrue(names["zip"].endswith(" - Alle Folgen.zip"), names)
        self.assertEqual(json.loads(self.request("/api/projects/example/status")[1])["download_zip"], names["zip"])
        card = json.loads(self.request("/api/projects")[1])["projects"][0]
        self.assertEqual((card["download_zip"], card["episodes"][0]["download_names"]),
                         (names["zip"], detail["episodes"][0]["download_names"]))
        # An English podcast's names are English, read anew once the brief changed.
        write_yaml(self.root / "project.yaml", {**read_yaml(self.root / "project.yaml"), "language": "en-US"})
        detail = json.loads(self.request("/api/projects/example")[1])
        self.assertTrue(detail["download_zip"].endswith(" - All episodes.zip"), detail["download_zip"])
        self.assertIn(" - Episode 01 - ", detail["episodes"][0]["download_names"][0])

    def test_audio_requires_checked_box_current_text_and_current_voices(self):
        folder = self.root / "episodes/ep_001"
        write_yaml(folder / "script.yaml", example_script().model_dump())
        (folder / "script.md").write_text("Text to read", encoding="utf-8")
        data = {"action":"audio", "episode":"ep_001", "script_hash":file_hash(folder / "script.yaml"),
                "readable_hash":file_hash(folder / "script.md"), "config_hash":project_hash(self.config)}
        with patch("podcast_automate.studio.subprocess.Popen") as process:
            self.assertEqual(self.request("/api/projects/example/start", data)[0], 400)
            data["approve_audio"] = True
            data["config_hash"] = "old voices"
            self.assertEqual(self.request("/api/projects/example/start", data)[0], 400)
            data["config_hash"] = project_hash(self.config)
            data["script_hash"] = "old text"
            self.assertEqual(self.request("/api/projects/example/start", data)[0], 400)
            process.assert_not_called()

    def test_the_jev_probe_switch_keeps_the_settings_hash_and_the_key_goes_only_to_runs_that_asked(self):
        """The switch has its own file: a brief proposal applied before stays applied, and a later one cannot turn
        the probe off by accident. The worker hands the OpenRouter key only to a script run that uses the probe."""
        before = json.loads(self.request("/api/projects/example")[1])
        self.assertFalse(before["jev_probe"])
        self.assertIsNone(probe_key(self.root, {"api_key": "test-key"}))
        status, body, _ = self.request("/api/projects/example/jev_probe", {"enabled": True})
        self.assertEqual(status, 200, body)
        after = json.loads(self.request("/api/projects/example")[1])
        self.assertTrue(after["jev_probe"])
        self.assertEqual((after["execution"], after["execution_hash"]), (before["execution"], before["execution_hash"]))
        self.assertEqual(probe_key(self.root, {"api_key": "test-key"}), "test-key")
        self.assertEqual(self.request("/api/projects/example/jev_probe", {"enabled": "yes"})[0], 400)
        # Saving the settings, as a proposal does, neither needs nor changes the switch.
        data = {"config": after["config"], "config_hash": after["config_hash"], "text": after["text"],
                "execution": {**after["execution"], "jev_probe": False}, "execution_hash": after["execution_hash"]}
        self.assertEqual(self.request("/api/projects/example/save", data)[0], 200)
        self.assertTrue(json.loads(self.request("/api/projects/example")[1])["jev_probe"])
        # A run keeps what it started with: the saved request decides, not today's switch.
        write_json(self.root / "runs/run_old/script_request.json", {"execution": {"text": "sequential", "audio": "sequential"}})
        self.assertIsNone(probe_key(self.root, {"api_key": "test-key"}, "run_old"))
        write_json(self.root / "runs/run_jev/script_request.json", {"execution": {"text": "sequential", "jev_probe": True}})
        self.request("/api/projects/example/jev_probe", {"enabled": False})
        self.assertEqual(probe_key(self.root, {"api_key": "test-key"}, "run_jev"), "test-key")

    def test_gemini_audio_can_be_selected_without_changing_script_inputs(self):
        detail = json.loads(self.request("/api/projects/example")[1])
        before = (self.root / "project.yaml").read_bytes()
        audio = AudioChoice(provider="openrouter_gemini_tts",
                            voices={"host_a":"Sadaltager","host_b":"Aoede"}).model_dump()
        data = {"config":detail["config"], "config_hash":detail["config_hash"], "text":detail["text"],
                "audio_settings":audio, "audio_hash":detail["audio_hash"]}
        self.assertEqual(self.request("/api/projects/example/save", data)[0], 200)
        self.assertEqual((self.root / "project.yaml").read_bytes(), before)
        saved = json.loads(self.request("/api/projects/example")[1])
        # Every Gemini recording gets its expression layer unless the choice says otherwise (the user, 2026-09-29).
        self.assertEqual(saved["audio_settings"], {**audio, "expression": True})
        self.assertEqual(saved["text"]["provider"], "codex_cli")
        self.assertEqual(self.request("/api/projects/example/save", data)[0], 400)
        catalog = json.loads(self.request("/api/bootstrap")[1])["audio_catalog"]
        self.assertEqual(len(catalog["openrouter_gemini_tts"]["voices"]), 30)

    def test_stale_audio_provider_approval_blocks_before_worker(self):
        folder = self.root / "episodes/ep_001"
        write_yaml(folder / "script.yaml", example_script().model_dump())
        (folder / "script.md").write_text("Read this", encoding="utf-8")
        data = {"action":"audio", "episode":"ep_001", "approve_audio":True,
                "script_hash":file_hash(folder / "script.yaml"), "readable_hash":file_hash(folder / "script.md"),
                "config_hash":project_hash(self.config), "audio_hash":"old provider"}
        with patch("podcast_automate.studio.subprocess.Popen") as process:
            self.assertEqual(self.request("/api/projects/example/start", data)[0], 400)
            process.assert_not_called()

    def test_gemini_sample_requires_a_deliberate_api_action(self):
        with patch("podcast_automate.studio.subprocess.Popen") as process:
            self.assertEqual(self.request("/api/projects/example/start",
                {"action":"audio_sample", "voice":"Aoede", "language":"de-DE"})[0], 400)
            self.assertEqual(self.request("/api/projects/example/start",
                {"action":"audio_sample", "voice":"Aiden", "language":"de-DE", "approve_sample":True})[0], 400)
            process.assert_not_called()

    def test_gemini_library_requires_batch_approval_and_passes_only_selected_language(self):
        with patch("podcast_automate.studio.subprocess.Popen") as process:
            for data in ({"action":"audio_samples", "language":"de-DE"},
                         {"action":"audio_samples", "language":"fr-FR", "approve_samples":True}):
                self.assertEqual(self.request("/api/projects/example/start", data)[0], 400)
            process.assert_not_called()
            process.return_value.stdin = io.StringIO()
            process.return_value.stdin.close = Mock()
            status = self.request("/api/projects/example/start",
                {"action":"audio_samples", "language":"de-DE", "approve_samples":True})[0]
            self.assertEqual(status, 200)
            payload = json.loads(process.return_value.stdin.getvalue())
            self.assertEqual(payload["language"], "de-DE")
            self.assertEqual(payload["action"], "audio_samples")

    def test_shared_sample_inventory_and_playback_are_read_only_without_key(self):
        from podcast_automate.voice_samples import sample_path, sample_settings
        audio = sample_path(self.app.projects, "Aoede", "de-DE")
        audio.parent.mkdir(parents=True)
        audio.write_bytes(b"0123456789")
        write_json(audio.with_suffix(".json"), {"settings":sample_settings("Aoede", "de-DE"), "sha256":file_hash(audio)})
        with patch("podcast_automate.speech.build_opener") as build:
            first = json.loads(self.request("/api/bootstrap")[1])
            self.assertEqual(first["voice_samples"]["de-DE"]["Aoede"]["url"], "/samples/gemini/de-DE/Aoede")
            detail = json.loads(self.request("/api/projects/example")[1])
            self.assertEqual(first["voice_samples"], detail["voice_samples"])
            status, body, headers = self.request("/samples/gemini/de-DE/Aoede", headers={"Range":"bytes=2-5"})
            self.assertEqual((status, body), (206, b"2345"))
            self.assertEqual(headers["Content-Type"], "audio/mpeg")
            self.assertEqual(self.request("/samples/gemini/en-US/Aoede")[0], 404)
            self.assertEqual(self.request("/samples/gemini/de-DE/Aiden")[0], 400)
            build.assert_not_called()
        self.assertEqual(Studio(self.workspace).bootstrap()["voice_samples"], first["voice_samples"])

    def test_a_conversation_sample_is_made_only_when_asked_with_the_google_key_and_then_played_from_the_library(self):
        from tests.test_google_speech import spoken_answer
        request = {"voices": {"host_a": "Erinome", "host_b": "Sadachbia"}, "styles": None, "language": "en-US"}
        with patch("podcast_automate.google_speech.build_opener") as build, patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            build.return_value.open.side_effect = spoken_answer
            status, body, _ = self.request("/api/pair-sample", request)
            view = json.loads(body)
            self.assertEqual((status, view["ready"]), (200, False))
            self.assertEqual(self.request(view["url"])[0], 404)
            status, body, _ = self.request("/api/pair-sample", {**request, "generate": True})
            self.assertEqual(json.loads(body)["code"], "google_key_required")
            build.return_value.open.assert_not_called()
            self.app.google_key = "AIza-google-test-key-0123"
            status, body, _ = self.request("/api/pair-sample", {**request, "generate": True})
            self.assertEqual((status, json.loads(body)["ready"]), (200, True), body)
            status, body, _ = self.request("/api/pair-sample", {**request, "generate": True})
            self.assertEqual(build.return_value.open.call_count, 1)
        status, audio, headers = self.request(json.loads(body)["url"])
        self.assertEqual((status, headers["Content-Type"]), (200, "audio/mpeg"))
        self.assertGreater(len(audio), 1000)
        self.assertEqual(self.request("/api/pair-sample", {**request, "voices": {"host_a": "Erinome", "host_b": "Erinome"}})[0], 400)

    def test_finished_audio_comes_from_exports_and_supports_seeking(self):
        folder = self.root / "episodes/ep_001"
        write_yaml(folder / "script.yaml", example_script().model_dump())
        (folder / "script.md").write_text("Script", encoding="utf-8")
        path = self.root / "exports/ep_001/run_test/audio.mp3"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"0123456789")
        write_json(path.parent / "audio_report.json", {"ai_marking_embedded": True})
        write_json(folder / "audio_latest.json", {"script_sha256":file_hash(folder / "script.yaml"),
            "voices":self.config.voice_profile, "parts":[{"audio":"exports/ep_001/run_test/audio.mp3"}]})
        detail = json.loads(self.request("/api/projects/example")[1])
        self.assertTrue(detail["episodes"][0]["audio_current"])
        self.assertEqual(detail["episodes"][0]["audio"], ["exports/ep_001/run_test/audio.mp3"])
        status, body, headers = self.request("/media/example/exports/ep_001/run_test/audio.mp3", headers={"Range":"bytes=2-5"})
        self.assertEqual((status, body), (206, b"2345"))
        self.assertEqual(headers["Content-Range"], "bytes 2-5/10")

    def test_a_pace_for_another_language_keeps_a_recording_current(self):
        # D-147: setting English slower and unhurried must not outdate this German project's recording; the same pace
        # for German does, since its recording would now be made otherwise.
        folder = self.root / "episodes/ep_001"
        write_yaml(folder / "script.yaml", example_script().model_dump())
        (folder / "script.md").write_text("Script", encoding="utf-8")
        choice = {"provider": "google_gemini_tts", "voices": {"host_a": "Erinome", "host_b": "Sadachbia"}, "expression": True}
        write_json(folder / "audio_latest.json", {"script_sha256": file_hash(folder / "script.yaml"), "voices": choice["voices"],
            "audio_generation": AudioChoice.model_validate(choice).model_dump(), "parts": []})
        calm = {"tempo": 0.93, "unhurried": True}
        for pace, current in (({}, True), ({"en-US": calm}, True), ({"de-DE": calm}, False)):
            write_json(self.root / "studio/audio.json", {**choice, "pace": pace})
            detail = json.loads(self.request("/api/projects/example")[1])
            self.assertEqual(detail["episodes"][0]["audio_current"], current, pace)

    def test_an_older_recording_names_what_changed_and_every_recording_its_length(self):
        # D-160: nineteen recordings said only "Aufnahme eines früheren Skript- oder Stimmenstands" (2026-10-07).
        folder = self.root / "episodes/ep_001"
        write_yaml(folder / "script.yaml", example_script().model_dump())
        (folder / "script.md").write_text("Script", encoding="utf-8")
        path = self.root / "exports/ep_001/run_test/audio.mp3"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"0123456789")
        choice = {"provider": "google_gemini_tts", "voices": {"host_a": "Erinome", "host_b": "Sadachbia"}, "expression": True}
        report = {"script_sha256": file_hash(folder / "script.yaml"), "voices": choice["voices"], "total_seconds": 2286.09,
                  "audio_generation": AudioChoice.model_validate(choice).model_dump(),
                  "parts": [{"audio": "exports/ep_001/run_test/audio.mp3", "duration_seconds": 2286.09}]}
        write_json(folder / "audio_latest.json", report)
        write_json(self.root / "studio/audio.json", choice)
        # Review 2026-11-14: an MP3 without the AI marking (D-154) is not current; a montage from the cache adds it.
        row = json.loads(self.request("/api/projects/example")[1])["episodes"][0]
        self.assertEqual((row["audio_current"], row["audio_stale"]), (False, ["ai_marking"]))
        write_json(path.parent / "audio_report.json", {"ai_marking_embedded": False})
        row = json.loads(self.request("/api/projects/example")[1])["episodes"][0]
        self.assertEqual((row["audio_current"], row["audio_stale"]), (False, ["ai_marking"]))
        write_json(path.parent / "audio_report.json", {"ai_marking_embedded": True})
        row = json.loads(self.request("/api/projects/example")[1])["episodes"][0]
        self.assertEqual((row["audio_current"], row["audio_stale"], row["audio_seconds"]), (True, [], 2286))
        write_json(self.root / "studio/audio.json", {**choice, "pace": {"de-DE": {"tempo": 0.93, "unhurried": True}}})
        self.assertEqual(json.loads(self.request("/api/projects/example")[1])["episodes"][0]["audio_stale"], ["pace"])
        write_json(folder / "audio_latest.json", {**report, "script_sha256": "older", "voices": {"host_a": "Aoede", "host_b": "Puck"}})
        write_json(self.root / "studio/audio.json", choice)
        card = json.loads(self.request("/api/projects")[1])["projects"][0]["episodes"][0]
        self.assertEqual(card["audio_stale"], ["script", "voices"])
        self.assertEqual(card["audio_seconds"], 2286)

    def test_the_page_polls_a_light_status_whose_version_follows_the_heavy_parts(self):
        # D-159: each 2.5 s poll carried the whole project, 2.5-3.7 MB with nineteen scripts (2026-10-07).
        folder = self.root / "episodes/ep_001"
        write_yaml(folder / "script.yaml", example_script().model_dump())
        (folder / "script.md").write_text("Script", encoding="utf-8")
        audio_id = "a" * 32
        write_json(self.root / "studio/audio_jobs" / (audio_id + ".json"), {"id": audio_id, "episode": "ep_001",
                   "status": "completed", "started_at": "2026-09-02T10:00:00+00:00",
                   "run": {"run_id": "run_a", "kind": "episode_audio", "stages": {"synthesis": {"status": "completed",
                           "outputs": {"exports/ep_001/x.mp3": "hash"}}}}})
        detail = json.loads(self.request("/api/projects/example")[1])
        status = json.loads(self.request("/api/projects/example/status")[1])
        self.assertEqual(status["content_version"], detail["content_version"])
        self.assertTrue(set(HEAVY_FIELDS).isdisjoint(status), sorted(status))
        self.assertIn("outputs", detail["audio_jobs"][0]["run"]["stages"]["synthesis"])
        self.assertNotIn("outputs", status["audio_jobs"][0]["run"]["stages"]["synthesis"])
        self.assertEqual(status["audio_jobs"][0]["run"]["stages"]["synthesis"]["status"], "completed")
        self.assertEqual({key: status[key] for key in ("chat", "config_hash", "key_reminder")},
                         {key: detail[key] for key in ("chat", "config_hash", "key_reminder")})
        # A changed script is a changed content: the page loads the whole project again.
        write_yaml(folder / "script.yaml", {**example_script().model_dump(), "title": "A revised title"})
        self.assertNotEqual(json.loads(self.request("/api/projects/example/status")[1])["content_version"],
                            status["content_version"])
        # The overview card carries the running and stopped recordings only, without their output hashes.
        stopped = "b" * 32
        write_json(self.root / "studio/audio_jobs" / (stopped + ".json"), {"id": stopped, "episode": "ep_002",
                   "status": "blocked", "started_at": "2026-09-03T10:00:00+00:00",
                   "run": {"run_id": "run_b", "kind": "episode_audio", "stages": {"synthesis": {"status": "blocked",
                           "outputs": {"x": "y"}}}}})
        card = json.loads(self.request("/api/projects")[1])["projects"][0]
        self.assertEqual([job["id"] for job in card["audio_jobs"]], [stopped])
        self.assertNotIn("outputs", card["audio_jobs"][0]["run"]["stages"]["synthesis"])

    def test_read_marks_and_listening_positions_stay_in_the_project(self):
        # D-163: kept on the server, so they follow the editor from the computer to the phone; the page itself keeps
        # nothing in browser storage, where a key must never land.
        recording = "exports/ep_001/run_test/audio.mp3"
        status, body, _ = self.request("/api/projects/example/reader_state", {"episode": "ep_001", "read": "hash-1"})
        self.assertEqual(status, 200, body)
        self.request("/api/projects/example/reader_state", {"recording": recording, "position": 754.6})
        self.request("/api/projects/example/reader_state", {"rate": 1.25})
        saved = json.loads(self.request("/api/projects/example")[1])["reader_state"]
        self.assertEqual(saved, {"read": {"ep_001": "hash-1"}, "positions": {recording: 754}, "heard": {}, "rate": 1.25})
        self.request("/api/projects/example/reader_state", {"recording": recording, "heard": True})
        self.request("/api/projects/example/reader_state", {"episode": "ep_001", "read": ""})
        saved = json.loads((self.root / "studio/reader_state.json").read_text(encoding="utf-8"))
        self.assertEqual((saved["read"], saved["positions"], saved["heard"]), ({}, {}, {recording: True}))
        for wrong in ({"episode": "../x", "read": "h"}, {"recording": "../outside.mp3", "position": 1},
                      {"recording": "exports/a.wav", "position": 1}, {"recording": recording, "position": -1},
                      {"rate": 9}, {"rate": "fast"}):
            with self.subTest(wrong=wrong):
                self.assertEqual(self.request("/api/projects/example/reader_state", wrong)[0], 400)
        # A refusal speaks the interface language (D-152); until 2026-11-14 these three were German in either.
        from podcast_automate import studio_text
        studio_text.save_setting(self.workspace, "en")
        for wrong in ({"episode": "../x", "read": "h"}, {"recording": "exports/a.wav", "position": 1}, {"rate": 9}):
            with self.subTest(english=wrong):
                answer = json.loads(self.request("/api/projects/example/reader_state", wrong)[1])
                self.assertEqual((answer["code"], answer["message_language"]), ("invalid_request", "en"))
                self.assertTrue(answer["error"].startswith("Invalid "), answer["error"])
        # Without the session token nothing is written.
        self.assertEqual(self.request("/api/projects/example/reader_state", {"rate": 1}, headers={"X-Studio-Token": "x"})[0], 403)

    def test_a_refusal_names_a_file_but_never_its_local_folders(self):
        """Review 2026-11-14: pipeline messages name absolute paths („Datei nicht lesbar: C:\\Users\\…\\project.yaml“), and
        the error answer passed them on to the page, in LAN mode to every device; a stop message never did."""
        (self.root / "project.yaml").write_text("topic: [unclosed\n", encoding="utf-8")
        status, body, _ = self.request("/api/projects/example")
        answer = json.loads(body)
        self.assertEqual((status, answer["code"]), (400, "invalid_project"))
        self.assertIn("project.yaml", answer["error"])
        self.assertNotIn(self.workspace.name, answer["error"])

    def test_every_request_gets_an_answer_even_after_an_unexpected_error(self):
        """Review 2026-11-14: an exception outside the refused kinds, such as the TimeoutExpired of a stop whose worker
        outlived taskkill's ten seconds, dropped the connection without an answer."""
        with patch.object(self.app, "stop", side_effect=subprocess.TimeoutExpired("taskkill", 10)), \
                patch("podcast_automate.studio.logger"):
            status, body, _ = self.request("/api/projects/example/stop", {})
        self.assertEqual((status, json.loads(body)["code"]), (500, "processing_failed"))

    def test_the_connection_checks_key_row_speaks_the_language_the_check_started_in(self):
        """D-152: the key row a Gemini or ElevenLabs check adds was German in either interface until 2026-11-14."""
        write_json(self.root / "studio/audio.json", AudioChoice(provider="google_gemini_tts",
                   voices={"host_a": "Erinome", "host_b": "Sadachbia"}).model_dump())
        # A fresh answer per call: perform adds its key row to the doctor's list.
        with patch("podcast_automate.studio_worker.inspect", side_effect=lambda *a, **k: {"ready": True, "checks": []}), \
                patch.dict(os.environ, {"GEMINI_API_KEY": "", "GOOGLE_API_KEY": ""}):
            english = perform(self.root, {"action": "check", "text": {}, "ui_language": "en"})
            german = perform(self.root, {"action": "check", "text": {}, "ui_language": "de", "google_key": "AIza-test-key"})
        self.assertEqual([(row["name"], row["detail"]) for row in english["checks"]["checks"]],
                         [("Google-Key", "Google key missing.")])
        self.assertEqual(german["checks"]["checks"][0]["detail"], "Key hinterlegt; noch kein API-Hörtest durchgeführt.")

    def test_restart_marks_unfinished_job_as_interrupted_and_keeps_run(self):
        write_json(self.root / "studio/job.json", {"id":"test", "status":"running", "action":"plan",
                                                  "run":{"run_id":"run_saved"}})
        detail = self.app.job(self.root)
        self.assertEqual(detail["status"], "interrupted")
        self.assertEqual(detail["run"]["run_id"], "run_saved")

    def test_real_worker_persists_failure_without_running_a_model(self):
        # A missing saved run fails before any provider or GPU access, exercising the real IPC path.
        with real_worker():
            status, _, _ = self.request("/api/projects/example/start", {"action":"resume", "run_id":"run_missing"})
        self.assertEqual(status, 200)
        self.app.worker(self.root).wait(timeout=10)
        result = self.app.job(self.root)
        self.assertEqual(result["status"], "blocked")
        self.assertIn("message", result)

    def test_second_launch_reopens_the_existing_workspace(self):
        from podcast_automate.studio import serve
        with patch("podcast_automate.studio.webbrowser.open") as opened, patch("builtins.print"):
            serve(self.workspace, self.server.server_port)
        opened.assert_called_once_with(f"http://127.0.0.1:{self.server.server_port}")

    def test_a_studio_of_another_folder_on_the_port_is_named_instead_of_opened(self):
        """Review 2026-12-23: on Windows a second server could bind the port of the first; it said it runs, and its
        browser window showed and changed the first one's projects."""
        from podcast_automate.studio import serve
        port = self.server.server_port
        with tempfile.TemporaryDirectory() as other, patch("podcast_automate.studio.webbrowser.open") as opened, \
                self.assertRaises(AppError) as refused:
            serve(Path(other), port)
        opened.assert_not_called()
        self.assertEqual(refused.exception.code, "port_in_use")
        self.assertIn(str(self.workspace), str(refused.exception))

    def test_a_port_is_bound_once_and_waited_for_while_the_replaced_server_closes(self):
        from podcast_automate.studio import bound_server
        port = self.server.server_port
        with self.assertRaises(OSError):
            make_server(self.workspace, port)
        with patch("podcast_automate.studio.PORT_WAIT_SECONDS", 0), self.assertRaises(AppError) as taken:
            bound_server(self.workspace, port)
        self.assertEqual(taken.exception.code, "port_in_use")
        with patch("podcast_automate.studio.time.sleep") as slept, \
                patch("podcast_automate.studio.make_server", side_effect=[OSError(errno.EADDRINUSE, "in use"), "server"]):
            self.assertEqual(bound_server(self.workspace, port), "server")
        slept.assert_called_once()

    def test_quitting_stops_new_starts_and_goes_on_when_a_job_cannot_be_stopped(self):
        with patch.object(self.app, "stop_all", side_effect=AppError("x", code="worker_stop")):
            self.assertEqual(self.request("/api/quit", {})[0], 400)
        self.assertFalse(self.app.stopping, "the Studio stays usable")
        with patch.object(self.server, "shutdown") as shutdown:
            self.assertEqual(self.request("/api/quit", {})[0], 200)
            self.assertTrue(self.app.stopping)
            for _ in range(100):
                if shutdown.called:
                    break
                time.sleep(0.01)
            shutdown.assert_called_once()

    def test_the_connection_check_works_before_the_first_project(self):
        """Review 2026-12-23: the start page of an empty workspace said nothing about what is missing, since the check
        needed a project."""
        self.assertTrue(json.loads(self.request("/api/bootstrap")[1])["capabilities"]["workspace_check"])
        self.app.elevenlabs_key = "sk_test"
        write_json(self.workspace / "projects/.studio-settings.json", {"audio": AudioChoice(provider="elevenlabs_tts",
                   voices={"host_a": "S87WJpstXs0Ge2ukRiXJ", "host_b": "VHYWoxffK1pFlM1dtRb0"}).model_dump()})
        free = []

        def inspect(runtime, **options):
            def other_request():  # Another thread: the lock is reentrant for its holder.
                free.append(self.app.mutex.acquire(blocking=False))
                if free[-1]:
                    self.app.mutex.release()
            probe = threading.Thread(target=other_request)
            probe.start()
            probe.join()
            self.assertFalse(options["include_tts"])
            return {"ready": False, "checks": [{"name": "ffmpeg", "ok": False, "detail": "Not on PATH"}]}
        with patch("podcast_automate.studio_worker.inspect", side_effect=inspect):
            status, body, _ = self.request("/api/check", {}, {"Accept-Language": "en"})
        self.assertEqual(status, 200, body)
        self.assertEqual(free, [True], "the check does not hold the Studio's lock")
        self.assertEqual([(row["name"], row["ok"]) for row in json.loads(body)["checks"]["checks"]],
                         [("ffmpeg", False), ("ElevenLabs-Key", True)])
        self.assertNotIn("sk_test", body.decode("utf-8"))
        self.assertEqual(self.request("/api/check", {}, {"X-Studio-Token": "stale"})[0], 403)

    def test_a_refused_request_is_answered_after_its_body_is_read(self):
        # A stale tab after a Studio restart posts with the old token. Refused before its body was read, the
        # connection was reset on Windows and the page reported "not reachable" instead of renewing its token.
        # The reset depends on timing, so the test pins the mechanism: the refusal reads the whole declared body first.
        from podcast_automate.studio import StudioHandler
        payload = {"kind": "gap", "run_id": "run_x", "task_id": "task_a", "reason": "x" * 100_000}
        real, drained = StudioHandler.drain, []

        def spy(handler):
            drained.append(handler.unread)
            real(handler)
            drained.append(handler.unread)
        with patch.object(StudioHandler, "drain", spy):
            status, body, _ = self.request("/api/projects/example/approve", payload, {"X-Studio-Token": "stale"})
        self.assertEqual((status, json.loads(body)["code"]), (403, "forbidden"))
        self.assertEqual(drained, [len(json.dumps(payload)), 0])

    def test_quit_is_a_protected_explicit_action(self):
        self.assertEqual(self.request("/api/quit", {}, {"X-Studio-Token":"wrong"})[0], 403)
        self.assertEqual(self.request("/api/quit", {})[0], 200)
        self.thread.join(timeout=3)
        self.assertFalse(self.thread.is_alive())

    def test_stop_terminates_only_the_owned_studio_process(self):
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: process.kill() if process.poll() is None else None)
        self.app.workers[self.root] = (process, False)
        write_json(self.root / "studio/job.json", {"id":"owned", "status":"running", "action":"assistant"})
        init_project(self.workspace / "projects/other", self.config)
        self.assertEqual(self.request("/api/projects/other/stop", {})[0], 400)
        self.assertIsNone(process.poll())
        self.assertEqual(self.request("/api/projects/example/stop", {})[0], 200)
        self.assertIsNotNone(process.poll())
        self.assertEqual(self.app.job(self.root)["status"], "interrupted")

    def test_stopped_run_preserves_checkpoints_budget_and_readable_drafts(self):
        run = RunManifest(run_id="run_stopped", kind="script", status="running", project_hash="config",
            input_hash="approved-inputs", stages={"writing": StageRecord(status="completed", attempts=1,
                outputs={"saved-file": "saved-hash"}), "polishing": StageRecord(status="running", attempts=2),
                "review": StageRecord()})
        work = manifest_path(self.root, run.run_id).parent
        write_yaml(work / "run_manifest.yaml", run.model_dump(mode="json"))
        write_json(work / "series_plan.json", example_plan().model_dump())
        write_json(work / "script_request.json", {"episode": None})
        draft = work / "drafts/ep_001.json"
        write_json(draft, example_script().model_dump())
        write_json(draft.with_suffix(".checkpoint.json"), {"sha256": file_hash(draft)})
        write_json(work / "budget.json", {"model_calls": 74, "search_rounds": 2})
        write_json(work / "plan_approval.json", {"plan_hash": "approved-outline"})
        write_json(work / "polishing/ep_001/checkpoint.json", {"candidate": {}, "repairs": 1})
        preserved = {p: p.read_bytes() for p in work.rglob("*.json")}
        write_json(self.root / "studio/job.json", {"id": "owned", "status": "running", "run": run.model_dump(mode="json")})
        job = record_interruption(self.root, expected_job_id="owned")
        saved = RunManifest.model_validate(read_yaml(work / "run_manifest.yaml"))
        self.assertEqual(job["status"], "interrupted")
        self.assertEqual(saved.status, "pending")
        self.assertEqual(saved.stages["writing"], run.stages["writing"])
        self.assertEqual(saved.stages["polishing"].status, "pending")
        self.assertEqual(saved.stages["polishing"].attempts, 2)
        self.assertEqual(saved.stages["polishing"].error.code, "interrupted")
        self.assertEqual(saved.input_hash, run.input_hash)
        self.assertEqual(job["run"], saved.model_dump(mode="json"))
        self.assertIsNone(job["progress"]["model_call_started_at"])
        self.assertEqual(job["progress"]["script_previews"][0]["script"], example_script().model_dump())
        self.assertEqual({p: p.read_bytes() for p in preserved}, preserved)
        with self.assertRaises(AppError):
            record_interruption(self.root, expected_job_id="another-job")

    def test_stop_record_does_not_overwrite_a_just_completed_job(self):
        completed = {"id": "finished", "status": "completed", "message": "Ready"}
        path = self.root / "studio/job.json"
        write_json(path, completed)
        before = path.read_bytes()
        self.assertEqual(record_interruption(self.root), completed)
        self.assertEqual(path.read_bytes(), before)


class OwnAudioTests(unittest.TestCase):
    """A project's own audio choice over the settings page's (D-177) and ElevenLabs' key and voices (D-176): Orlagau,
    2026-10-19, was to be spoken by ElevenLabs in a copy while the original and every other project kept Google."""
    request = StudioHttpTests.request

    def setUp(self):
        StudioHttpTests.setUp(self)
        self.google = {"provider": "google_gemini_tts", "voices": {"host_a": "Erinome", "host_b": "Sadachbia"}}
        write_json(self.workspace / "projects/.studio-settings.json", {"audio": self.google})
        self.eleven = {"provider": "elevenlabs_tts", "voices": {"host_a": "S87WJpstXs0Ge2ukRiXJ",
                                                                "host_b": "VHYWoxffK1pFlM1dtRb0"}}

    def detail(self):
        return json.loads(self.request("/api/projects/example")[1])

    def test_a_project_speaks_with_its_own_choice_until_it_follows_the_settings_again(self):
        self.assertEqual((self.detail()["audio_own"], self.detail()["audio_settings"]["provider"]),
                         (False, "google_gemini_tts"))
        status, body, _ = self.request("/api/projects/example/audio_own", {"audio": self.eleven})
        self.assertEqual(status, 200, body)
        detail = self.detail()
        self.assertEqual((detail["audio_own"], detail["audio_settings"]["provider"], detail["audio_settings"]["expression"]),
                         (True, "elevenlabs_tts", True))
        # Its key is missing, and the reminder names it for this project only.
        self.assertIn({"need": "elevenlabs_audio", "projects": ["A test project"], "key": "elevenlabs"},
                      detail["key_reminder"])
        status, body, _ = self.request("/api/projects/example/audio_own", {"audio": {**self.eleven, "voices": {
            "host_a": "Erinome", "host_b": "Sadachbia"}}})
        self.assertEqual(status, 400, "Gemini's voice names are no ElevenLabs voice ids")
        self.request("/api/projects/example/audio_own", {"audio": None})
        self.assertEqual((self.detail()["audio_own"], self.detail()["audio_settings"]["provider"]),
                         (False, "google_gemini_tts"))

    def test_a_three_host_project_on_elevenlabs_needs_its_third_voice_chosen(self):
        # ElevenLabs speaks the account's voices and has no third one to fall back on (D-179): the Geld podcast's
        # Ea-nasir, 2026-10-21, on a project's own ElevenLabs choice.
        config = read_yaml(self.root / "project.yaml")
        write_yaml(self.root / "project.yaml", {**config, "third_host": {"name": "Ea-nasir", "role": "A copper trader."}})
        status, body, _ = self.request("/api/projects/example/audio_own", {"audio": self.eleven})
        self.assertEqual((status, json.loads(body)["code"]), (400, "third_voice_required"))
        self.assertFalse(self.detail()["audio_own"], "a refused choice is not stored")
        third = "LeoVoice0123456789ab"
        status, body, _ = self.request("/api/projects/example/audio_own", {"audio": {**self.eleven, "third_voice": third}})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.detail()["audio_settings"]["third_voice"], third)

    def test_a_three_host_project_on_the_workspaces_elevenlabs_without_its_voice_still_opens(self):
        """Review 2026-11-14: a three-host project following the settings page's ElevenLabs choice, which has no third
        voice, failed its page and its overview card with third_voice_required as soon as an episode was published.
        The page names the missing voice itself (audio.block.third_voice); its recording counts as changed voices."""
        config = read_yaml(self.root / "project.yaml")
        write_yaml(self.root / "project.yaml", {**config, "third_host": {"name": "Ea-nasir", "role": "A copper trader."}})
        write_json(self.workspace / "projects/.studio-settings.json", {"audio": self.eleven})
        write_yaml(self.root / "episodes/ep_001/script.yaml", example_script().model_dump())
        (self.root / "episodes/ep_001/script.md").write_text("# Folge 1\n", encoding="utf-8")
        write_json(self.root / "episodes/ep_001/audio_latest.json", {"script_sha256": "old", "parts": []})
        status, body, _ = self.request("/api/projects/example")
        self.assertEqual(status, 200, body)
        self.assertFalse(json.loads(body)["episodes"][0]["audio_current"])
        status, body, _ = self.request("/api/projects")
        self.assertNotIn("unavailable", json.loads(body)["projects"][0], body)

    def test_the_elevenlabs_key_is_stored_under_its_kind_and_lists_the_accounts_voices(self):
        status, body, _ = self.request("/api/elevenlabs/voices", {})
        self.assertEqual((status, json.loads(body)["code"]), (400, "elevenlabs_key_required"))
        key = "sk_" + "0123456789abcdef" * 3
        states = json.loads(self.request("/api/key", {"key": key, "kind": "elevenlabs"})[1])
        self.assertEqual((states["elevenlabs_key_available"], states["key_sources"]["elevenlabs"]), (True, "session"))
        voices = [{"voice_id": "S87WJpstXs0Ge2ukRiXJ", "name": "Pauli"}]
        with patch("podcast_automate.studio.account_voices", return_value=voices) as listed:
            status, body, _ = self.request("/api/elevenlabs/voices", {})
        self.assertEqual((status, json.loads(body)), (200, {"voices": voices}))
        self.assertEqual(listed.call_args.args, (key,))
        # A key pasted into the chat never reaches a text model.
        status, body, _ = self.request("/api/projects/example/start", {"action": "assistant", "message": f"Key: {key}"})
        self.assertEqual((status, json.loads(body)["code"]), (400, "credential_in_prompt"))


class WorkspaceSettingsTests(unittest.TestCase):
    """The settings page (studio_settings): one text model, audio, execution, pre-approvals, research limits and time
    limit for every project, the user's choice of 2026-10-03. Before, each project kept its own."""
    request = StudioHttpTests.request

    def setUp(self):
        StudioHttpTests.setUp(self)
        patcher = patch.dict(os.environ, {"PLA_SUBSCRIPTIONS_STORE": str(self.workspace / "subscriptions.json")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.other = self.workspace / "projects" / "second"
        init_project(self.other, TopicBrief(topic="A second project", voice_profile={"host_a": "Aiden", "host_b": "Vivian"}))
        # The first project was changed last, so a first visit shows its values.
        write_json(self.root / "studio/text.json", {"provider": "codex_cli", "model": "gpt-6-astra", "reasoning_effort": "xhigh",
                                                    "max_output_tokens": 32768})
        later = time.time() + 60
        os.utime(self.root / "project.yaml", (later, later))

    def view(self):
        return json.loads(self.request("/api/settings")[1])

    def test_a_settings_file_held_for_a_moment_is_read_again_not_taken_for_missing(self):
        """Review 2026-11-14: on Windows a reader meets a sharing violation for a moment while the settings page replaces
        the file, or while a virus scanner holds it. Read as "no workspace settings", that read gave a worker the
        project's own limits, text model and web search."""
        from podcast_automate import studio_settings
        write_json(self.workspace / "projects/.studio-settings.json", {"web_search": "perplexity",
                   "text": {"provider": "claude_code"}})
        original, failures = Path.read_text, [PermissionError(13, "sharing violation") for _ in range(4)]

        def held(path, *args, **kwargs):
            if path.name == ".studio-settings.json" and failures:
                raise failures.pop()
            return original(path, *args, **kwargs)
        with patch.object(studio_settings, "SHARING_VIOLATIONS", True, create=True), \
                patch.object(Path, "read_text", held):
            self.assertEqual(studio_settings.web_search(self.root), "perplexity")
            self.assertEqual(studio_settings.text_data(self.root)["provider"], "claude_code")
        self.assertEqual(failures, [])

    def test_the_web_search_through_perplexity_is_a_workspace_choice_with_a_money_limit_and_its_key(self):
        """D-151: searching through Perplexity bills its key, so the setting needs a money limit; projects then name the
        missing Perplexity key, and a started job hands the Studio's key to its worker on stdin only."""
        view = json.loads(self.request("/api/settings")[1])
        self.assertEqual(view["settings"]["web_search"], "model")
        values = {**view["settings"], "web_search": "perplexity"}
        status, body, _ = self.request("/api/settings", {"settings": values, "hash": view["hash"], "claude_extra_usage": False})
        self.assertEqual((status, json.loads(body)["code"]), (400, "cost_limit_required"))
        status, body, _ = self.request("/api/settings", {"settings": {**values, "web_search": "anywhere"},
                                                         "hash": view["hash"], "claude_extra_usage": False})
        self.assertEqual(status, 400)
        values["research_limits"] = {**values["research_limits"], "cost_usd": 20.0}
        status, body, _ = self.request("/api/settings", {"settings": values, "hash": view["hash"], "claude_extra_usage": False})
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["settings"]["web_search"], "perplexity")
        with patch.dict(os.environ, {"PERPLEXITY_API_KEY": ""}):
            reminder = json.loads(self.request("/api/projects/example")[1])["key_reminder"]
            self.assertIn("perplexity_search", [row["need"] for row in reminder])
            status, body, _ = self.request("/api/key", {"key": "pplx-test-key-0123456789", "kind": "perplexity"})
            self.assertEqual(json.loads(body)["perplexity_key_available"], True)
            status, body, _ = self.request("/api/projects/example/start",
                                           {"action": "assistant", "message": "Key: pplx-another-key-0123456789"})
            self.assertIn("Perplexity-Key", json.loads(body)["error"])
            with patch("podcast_automate.studio.subprocess.Popen") as process:
                process.return_value.stdin = io.StringIO()
                process.return_value.stdin.close = Mock()
                process.return_value.poll.return_value = None
                status, body, _ = self.request("/api/projects/example/start", {"action": "research"})
                self.assertEqual(status, 200, body)
                self.assertEqual(json.loads(process.return_value.stdin.getvalue())["perplexity_key"],
                                 "pplx-test-key-0123456789")
            stop_fake_workers(self.app)

    def test_the_contact_address_for_unpaywall_is_a_workspace_setting_every_project_reads(self):
        """Until 2026-11-03 only PLA_UNPAYWALL_EMAIL enabled Unpaywall, which no Studio run of this workspace had set.
        The address is no secret: it is saved with the settings, and each worker reads it where it starts."""
        from podcast_automate import studio_settings
        view = self.view()
        self.assertEqual(view["settings"]["unpaywall_email"], "")
        for wrong in ("no address", "reader@example", 42):
            status, body, _ = self.request("/api/settings", {"settings": {**view["settings"], "unpaywall_email": wrong},
                                                             "hash": view["hash"], "claude_extra_usage": False})
            self.assertEqual((status, json.loads(body)["code"]), (400, "invalid_request"), wrong)
        status, body, _ = self.request("/api/settings", {"settings": {**view["settings"],
                                                                      "unpaywall_email": " reader@example.org "},
                                                         "hash": view["hash"], "claude_extra_usage": False})
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["settings"]["unpaywall_email"], "reader@example.org")
        self.assertEqual([studio_settings.unpaywall_email(root) for root in (self.root, self.other)],
                         ["reader@example.org"] * 2)
        saved = self.view()
        status, body, _ = self.request("/api/settings", {"settings": {**saved["settings"], "unpaywall_email": ""},
                                                         "hash": saved["hash"], "claude_extra_usage": False})
        self.assertEqual(status, 200, body)
        self.assertEqual(studio_settings.unpaywall_email(self.root), "", "an empty field leaves Unpaywall out again")

    def test_saved_settings_hold_for_every_project_and_runs_take_them(self):
        from podcast_automate import studio_allowances
        from podcast_automate.execution import selected_execution
        from podcast_automate.speech import selected_audio
        from podcast_automate.storage import load_project
        first = self.view()
        self.assertEqual((first["global"], first["source_project"], first["settings"]["text"]["model"]),
                         (False, "example", "gpt-6-astra"))
        values = {**first["settings"],
                  "text": {"provider": "openrouter", "model": "anthropic/claude-opus-5.5", "reasoning_effort": "medium",
                           "max_output_tokens": 65536},
                  "audio": {"provider": "openrouter_gemini_tts", "voices": {"host_a": "Sadaltager", "host_b": "Aoede"},
                            "pauses": {"same_speaker_ms": 300, "speaker_change_ms": 500, "chapter_break_ms": 1000}},
                  "execution": {"text": "parallel", "audio": "parallel"},
                  "allowances": {"fresh_attempts": 2, "extra_calls": 250},
                  "research_limits": {"model_calls": 1200, "sources": 150, "search_rounds": 48},
                  "text_timeout_seconds": 5400}
        # A text model billed to a key needs a money limit before it can be saved (D-146).
        status, body, _ = self.request("/api/settings", {"settings": values, "hash": first["hash"], "claude_extra_usage": True})
        self.assertEqual((status, json.loads(body)["code"]), (400, "cost_limit_required"))
        values["research_limits"]["cost_usd"] = 80.0
        status, body, _ = self.request("/api/settings", {"settings": values, "hash": first["hash"], "claude_extra_usage": True})
        self.assertEqual(status, 200, body)
        saved = json.loads(body)
        self.assertEqual((saved["global"], saved["source_project"], saved["claude_extra_usage"]), (True, None, True))
        for root in (self.root, self.other):
            with self.subTest(project=root.name):
                detail = json.loads(self.request(f"/api/projects/{root.name}")[1])
                self.assertTrue(detail["settings_global"])
                self.assertEqual((detail["text"]["model"], detail["text"]["max_output_tokens"]), ("anthropic/claude-opus-5.5", 65536))
                config = load_project(root)
                audio = selected_audio(root, config)
                self.assertEqual((audio.provider, audio.voices["host_a"], audio.pauses.chapter_break_ms), ("openrouter_gemini_tts", "Sadaltager", 1000))
                self.assertEqual((selected_execution(root).text, selected_execution(root).audio), ("parallel", "parallel"))
                self.assertEqual(studio_allowances.allowances(root), {"fresh_attempts": 2, "extra_calls": 250})
                self.assertEqual((config.research_limits.model_calls, config.runtime.text_timeout_seconds), (1200, 5400))
        self.assertEqual(read_json(self.root / "studio/text.json")["model"], "gpt-6-astra", "the project's own file is left as it was")
        # A project save keeps to the brief and leaves the settings to their page.
        detail = json.loads(self.request("/api/projects/example")[1])
        status, body, _ = self.request("/api/projects/example/save", {"config": detail["config"], "config_hash": detail["config_hash"],
            "text": {"provider": "codex_cli"}, "audio_settings": detail["audio_settings"], "audio_hash": detail["audio_hash"]})
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(self.request("/api/projects/example")[1])["text"]["model"], "anthropic/claude-opus-5.5")
        self.assertEqual(read_json(self.root / "studio/text.json")["model"], "gpt-6-astra")

    def test_a_stale_page_or_a_time_limit_out_of_range_saves_nothing(self):
        first = self.view()
        self.assertEqual(self.request("/api/settings", {"settings": first["settings"], "hash": "stale", "claude_extra_usage": False})[0], 400)
        for minutes in (1, 600):
            with self.subTest(minutes=minutes):
                status, _, _ = self.request("/api/settings", {"settings": {**first["settings"], "text_timeout_seconds": minutes * 60},
                                                              "hash": first["hash"], "claude_extra_usage": False})
                self.assertEqual(status, 400)
        self.assertEqual(self.request("/api/settings", {"settings": first["settings"], "hash": first["hash"]})[0], 400,
                         "Claude's switch is part of every save")
        self.assertFalse((self.workspace / "projects" / ".studio-settings.json").exists())
        self.assertFalse(self.view()["global"])


def episode_run(status="completed"):
    """A stand-in for run_script that writes nothing and ends as ``status``."""
    def write(root, *, episode=None, run_id=None, **kwargs):
        return RunManifest(run_id=run_id or f"run_{episode}", kind="script", project_hash="p", input_hash="i",
                           status=status, stages={})
    return write


def unwritten(*episodes):
    return [{"episode_id": episode, "title": episode, "run_id": None} for episode in episodes]


class SeriesAheadTests(unittest.TestCase):
    """D-293: the Studio shows the episodes a series works on beside the one its job shows, and a stopped worker leaves
    none of their runs marked as running."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        for episode, stage in (("ep_001", "review"), ("ep_002", "story")):
            write_yaml(self.root / f"runs/run_{episode}/run_manifest.yaml", self.running(episode, stage))
        write_json(self.root / "studio/series_runs.json", {"outline": "run_outline", "stopping": False, "runs": [
            {"episode": "ep_001", "run_id": "run_ep_001", "state": "reviewing"},
            {"episode": "ep_002", "run_id": "run_ep_002", "state": "writing"}]})
        self.job = {"id": "job_series", "action": "episodes", "status": "running", "outline": "run_outline",
                    "run": self.running("ep_001", "review")}
        write_json(self.root / "studio/job.json", self.job)

    @staticmethod
    def running(episode, stage):
        return RunManifest(run_id=f"run_{episode}", kind="script", project_hash="p", input_hash="i", status="running",
                           stages={name: StageRecord(status="running" if name == stage else "pending")
                                   for name in ("story", "review")}).model_dump(mode="json")

    def test_a_stopped_worker_leaves_every_run_of_the_series_open(self):
        job = record_interruption(self.root, expected_job_id="job_series")
        self.assertEqual((job["status"], job["run"]["stages"]["review"]["error"]["code"]), ("interrupted", "interrupted"))
        ahead = read_yaml(self.root / "runs/run_ep_002/run_manifest.yaml")
        self.assertEqual((ahead["status"], ahead["stages"]["story"]["status"]), ("pending", "pending"))
        self.assertEqual({row["state"] for row in read_json(self.root / "studio/series_runs.json")["runs"]}, {"stopped"})

    def test_a_stopped_job_of_one_episode_leaves_the_series_runs_alone(self):
        write_json(self.root / "studio/job.json", {**self.job, "action": "episode"})
        record_interruption(self.root, expected_job_id="job_series")
        self.assertEqual(read_yaml(self.root / "runs/run_ep_002/run_manifest.yaml")["status"], "running")

    def test_the_running_job_names_the_episodes_beside_its_own(self):
        app = Studio(self.root.parent)
        with patch.object(app, "worker", return_value=Mock()):
            self.assertEqual(app.job(self.root)["series_ahead"], [{"episode": "ep_002", "state": "writing"}])
            self.assertNotIn("series_ahead", app.job(self.root, light=True), "the project card stays light")
            write_json(self.root / "studio/job.json", {**self.job, "outline": "run_other"})
            self.assertNotIn("series_ahead", app.job(self.root), "the runs of another outline's series")


class StopAfterEpisodeTests(unittest.TestCase):
    """D-207, „Nach dieser Folge anhalten“ (2026-11-10: the user wanted Geld S2's „Alle restlichen“ to end after episode
    2, and only stopping it at the next episode's start could do that): the series job ends once the episode it
    writes is published and read for its tags, and the wish belongs to that one job."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        write_json(self.root / "studio/job.json", {"id": "job_series", "action": "episodes", "status": "running"})

    def series(self, *, wish_for=None, resumed=None, wish=None):
        """write_in_order over three outline episodes with the pipeline replaced; the wish arrives while ep_001 runs.
        ``wish_for`` names a job as a wish from before 2026-11-14 did; ``wish`` is the whole record."""
        from podcast_automate import studio_worker
        written, read = [], []

        def write(root, *, episode=None, run_id=None, place=None, **kwargs):
            if run_id:
                return RunManifest(run_id=run_id, kind="script", project_hash="p", input_hash="i", status="completed",
                                   stages={})
            if (wish_for or wish) and not written:
                write_json(root / "studio/stop_after_episode.json", wish or {"job_id": wish_for, "asked_at": "now"})
            written.append(episode)
            return RunManifest(run_id=f"run_{episode}", kind="script", project_hash="p", input_hash="i",
                               status="completed", stages={})

        def upcoming(root, outline):
            return next((e for e in ("ep_001", "ep_002", "ep_003") if e not in written), None)
        write_yaml(self.root / "project.yaml", TopicBrief(topic="Probe").model_dump(mode="json"))
        with patch.object(studio_worker, "run_script", side_effect=write), \
                patch.object(studio_worker, "next_episode", side_effect=upcoming), \
                patch.object(studio_worker, "outline_episodes", return_value=unwritten("ep_001", "ep_002", "ep_003")), \
                patch.object(studio_worker, "express_published", side_effect=lambda root, run, key: read.append(run.run_id)), \
                patch.object(studio_worker, "series_review_after", return_value={"status": "completed"}), \
                patch.object(studio_worker, "probe_key", return_value=None):
            result = studio_worker.write_in_order(self.root, "run_outline", {}, {}, {}, chain=True, resumed=resumed)
        return result, written, read

    def test_the_job_ends_after_the_episode_it_writes_with_its_tags_read(self):
        result, written, read = self.series(wish_for="job_series")
        self.assertEqual((written, read), (["ep_001"], ["run_ep_001"]), "ep_001 is finished, ep_002 never starts")
        self.assertEqual((result["stopped_after_episode"], result["next_episode"]), (True, "ep_002"))
        self.assertNotIn("series_review", result, "the series is not written through, so it is not reviewed")
        self.assertFalse((self.root / "studio/stop_after_episode.json").exists(), "the wish is used up")

    def test_a_wish_of_another_job_or_none_writes_every_remaining_episode(self):
        for wish in ("job_earlier", None):
            with self.subTest(wish=wish):
                result, written, _ = self.series(wish_for=wish)
                self.assertEqual(written, ["ep_001", "ep_002", "ep_003"])
                self.assertNotIn("stopped_after_episode", result)
                self.assertEqual(result["series_review"], {"status": "completed"})

    def test_the_wish_goes_on_with_a_resume_of_its_run_and_ends_with_a_new_script_job(self):
        """Codex review on #25: a series job asked to stop that pauses for quota is resumed by the scheduler as a new
        job; the wish must name that job, or the resumed episode writes on past it. A wish from before 2026-11-14 names
        only its job; work of another lane leaves it (review 2026-11-14, see the next test)."""
        from podcast_automate.studio import carry_stop_after
        wish = self.root / "studio/stop_after_episode.json"
        previous = {"id": "job_series", "action": "episodes", "status": "waiting_for_quota",
                    "run": {"run_id": "run_ep_002"}}
        # A resume carries its saved run (Studio.start), whose kind names its lane.
        resume = {"id": "job_new", "action": "resume", "run": {"run_id": "run_ep_002", "kind": "script"}}
        cases = [
            ("the scheduler resumes the paused run", resume, {"run_id": "run_ep_002", "series": "run_outline"}, "job_new"),
            ("a resume of another run", {**resume, "run": {"run_id": "run_other", "kind": "script"}},
             {"run_id": "run_other", "series": "run_outline"}, None),
            ("a resume outside a series", resume, {"run_id": "run_ep_002"}, None),
            ("other new work", {"id": "job_new", "action": "research"}, {}, "job_series"),
        ]
        for name, job, payload, expected in cases:
            with self.subTest(name):
                write_json(wish, {"job_id": "job_series", "asked_at": "then"})
                carry_stop_after(self.root, previous, job, payload)
                self.assertEqual(read_json(wish)["job_id"] if wish.exists() else None, expected)
        wish.unlink(missing_ok=True)
        carry_stop_after(self.root, previous, cases[0][1], cases[0][2])
        self.assertFalse(wish.exists(), "no wish, nothing to carry")
        write_json(wish, {"job_id": "job_earlier", "asked_at": "then"})
        carry_stop_after(self.root, previous, cases[0][1], cases[0][2])
        self.assertFalse(wish.exists(), "a wish of an older job is not the paused job's")

    def test_a_resumed_series_stops_before_its_next_episode(self):
        """The resumed run had published its episode: the wish ends the series before the next one begins."""
        write_json(self.root / "studio/stop_after_episode.json", {"job_id": "job_series", "asked_at": "now"})
        result, written, _ = self.series(resumed="run_resumed")
        self.assertEqual(written, [])
        self.assertEqual((result["run"]["run_id"], result["next_episode"]), ("run_resumed", "ep_001"))

    def test_a_wish_names_the_series_it_ends_whichever_job_writes_it(self):
        """Since 2026-11-14 the wish names the outline whose remaining episodes it ends, not one job."""
        result, written, _ = self.series(wish={"outline": "run_outline", "job_id": "job_earlier", "asked_at": "now"})
        self.assertEqual((written, result["stopped_after_episode"]), (["ep_001"], True))
        result, written, _ = self.series(wish={"outline": "run_other", "job_id": "job_series", "asked_at": "now"})
        self.assertEqual(written, ["ep_001", "ep_002", "ep_003"], "a wish for another outline is not this series'")

    def test_the_wish_outlives_other_work_while_its_series_is_stopped(self):
        """Review 2026-11-14: an „Alle restlichen“ job asked to stop after its episode stopped on an expired login; the
        card's own „Verbindungen prüfen“ started a check, which removed the wish, and the automatic resume after the login
        wrote every remaining episode. A chat, a check, a voice sample or a run of another lane leaves the wish; the
        series' resume takes it on; a new job of the script lane supersedes the series and ends it."""
        from podcast_automate.studio import carry_stop_after
        wish = self.root / "studio/stop_after_episode.json"
        stopped = {"id": "job_series", "action": "episodes", "status": "blocked", "outline": "run_outline",
                   "run": {"run_id": "run_ep_002", "kind": "script"}}
        write_json(wish, {"outline": "run_outline", "run_id": "run_ep_002", "job_id": "job_series", "asked_at": "then"})
        previous = stopped
        for job in ({"id": "job_check", "action": "check"}, {"id": "job_chat", "action": "assistant"},
                    {"id": "job_research", "action": "research"}):
            carry_stop_after(self.root, previous, job, {})
            self.assertEqual(read_json(wish)["outline"], "run_outline", job["action"])
            previous = job
        resume = {"id": "job_resume", "action": "resume", "run": {"run_id": "run_ep_002", "kind": "script"}}
        carry_stop_after(self.root, previous, resume, {"run_id": "run_ep_002", "series": "run_outline"})
        self.assertEqual((read_json(wish)["outline"], read_json(wish)["job_id"]), ("run_outline", "job_resume"))
        script_jobs = [({"id": "job_n", "action": "episodes"}, {"run_id": "run_outline"}),
                       ({"id": "job_n", "action": "episode"}, {"run_id": "run_outline"}),
                       ({"id": "job_n", "action": "revise"}, {"episode": "ep_001"}),
                       ({**resume, "run": {"run_id": "run_rev", "kind": "script"}}, {"run_id": "run_rev"}),
                       (resume, {"run_id": "run_ep_002", "series": "run_other_outline"})]
        for job, payload in script_jobs:
            with self.subTest(job=job["action"], payload=payload):
                write_json(wish, {"outline": "run_outline", "job_id": "job_series", "asked_at": "then"})
                carry_stop_after(self.root, stopped, job, payload)
                self.assertFalse(wish.exists())
        # A wish from before 2026-11-14 names only its job: pinned to that job's outline before other work replaces it.
        write_json(wish, {"job_id": "job_series", "asked_at": "then"})
        carry_stop_after(self.root, stopped, {"id": "job_check", "action": "check"}, {})
        self.assertEqual(read_json(wish)["outline"], "run_outline")


class StudioStopTests(unittest.TestCase):
    """Stops as the Studio reports them: a readable message, an honest automatic resume, a run that stays visible."""
    setUp = StudioHttpTests.setUp
    request = StudioHttpTests.request

    def research_run(self, run_id="run_r", status="blocked", error=None, stage_status=None):
        run = RunManifest(run_id=run_id, kind="research", status=status, project_hash="p", input_hash="i",
                          stages={"dossier": StageRecord(status=stage_status or status, attempts=1, error=error)})
        write_yaml(manifest_path(self.root, run_id).parent / "run_manifest.yaml", run.model_dump(mode="json"))
        return run.model_dump(mode="json")

    def started(self):
        process = Mock(stdin=io.StringIO())
        process.poll.return_value = None
        return patch("podcast_automate.studio.subprocess.Popen", return_value=process)

    def test_stop_messages_are_german_without_cli_advice_local_paths_or_internal_ids(self):
        from podcast_automate.studio_messages import user_text
        english = user_text("Unanchored review disagreement; no automatic new research. Der Aufruf wurde 2 Mal wiederholt.")
        self.assertTrue(english["message"].startswith("Die Gesamtprüfung erhebt einen Einwand"))
        self.assertIn("Der Aufruf wurde 2 Mal wiederholt.", english["message"])
        self.assertIn("Unanchored review disagreement", english["detail"])
        rejected = user_text("Codex answered, but the answer violates its output contract: findings.0.support: Input should be x. "
                             "Return the complete answer again with exactly these defects corrected.")
        self.assertEqual(rejected["message"], "Die Antwort von Codex passte nicht zum erwarteten Format (findings.0.support).")
        self.assertEqual(user_text("Abo-Kontingent erreicht. Später mit 'pla resume' fortsetzen.")["message"],
                         "Abo-Kontingent erreicht. Später mit „Fortsetzen“ weitermachen.")
        needed = self.root / "runs" / "run_x" / "research_needed.md"
        self.assertEqual(user_text(f"Erforderliche Erklärgrundlagen fehlen: {needed}", self.root)["message"],
                         "Erforderliche Erklärgrundlagen fehlen: runs/run_x/research_needed.md")
        receipt = user_text("Lokale Verarbeitung fehlgeschlagen. Technische Details: runs/run_x/failures/dossier_1.txt", self.root)
        self.assertEqual((receipt["message"], receipt["file"]),
                         ("Lokale Verarbeitung fehlgeschlagen.", "runs/run_x/failures/dossier_1.txt"))
        self.assertEqual(user_text("Siehe src_0cca2395cb73c72c#sec_6891d807643ea0ef.")["message"], "Siehe Quellenstelle.")
        self.assertEqual(user_text("Folge ist zu lang. Die automatische Aufteilung folgt im Serien-Meilenstein.")["message"],
                         "Folge ist zu lang.")
        self.assertIsNone(user_text("Gespeicherte Rechercheänderung passt nicht zu ihren Eingaben.")["detail"])

    def test_a_stopped_job_names_its_newest_code_and_a_cleaned_message(self):
        run = self.research_run(error=Failure(code="interrupted", message="Angehalten."))
        write_json(self.root / "studio/job.json", {"id": "j", "action": "resume", "status": "blocked", "run": run,
                   "error_code": "inputs_changed", "message": "Rechercheeingaben geändert. Später mit pla resume fortsetzen."})
        job = self.app.job(self.root)
        # The worker's own refusal is newer than the interruption the stage still records.
        self.assertEqual((job["stop"]["code"], job["stop"]["run_kind"]), ("inputs_changed", "research"))
        self.assertNotIn("pla resume", job["message"])
        self.assertIn("pla resume", json.loads((self.root / "studio/job.json").read_text(encoding="utf-8"))["message"])

    def test_only_a_resume_the_scheduler_will_start_is_announced(self):
        past = "2026-01-01T00:00:00+00:00"
        run = self.research_run(status="waiting_for_quota", error=Failure(code="subscriptions_exhausted", message="leer"))
        job = {"id": "j", "action": "resume", "status": "waiting_for_quota", "retry_at": past, "run": run}
        write_json(self.root / "studio/job.json", job)
        self.assertEqual(self.app.job(self.root)["auto_resume_at"], past)
        # Empty OpenRouter credit does not come back by waiting: neither announced nor scheduled.
        credits = self.research_run(status="waiting_for_quota", error=Failure(code="openrouter_credits", message="leer"))
        write_json(self.root / "studio/job.json", {**job, "run": credits})
        self.assertNotIn("auto_resume_at", self.app.job(self.root))
        self.assertEqual(self.app.due_resumes(), [])
        # A chat has no run to resume, so no time is promised.
        write_json(self.root / "studio/job.json", {"id": "c", "action": "assistant", "status": "waiting_for_quota",
                                                   "retry_at": past, "run": None})
        self.assertNotIn("auto_resume_at", self.app.job(self.root))
        write_json(self.root / "studio/job.json", {**job, "auto_resume_count": 3})
        self.assertTrue(self.app.job(self.root)["auto_resume_exhausted"])

    def test_a_paused_run_stays_the_project_job_behind_a_chat_and_a_later_audio_job(self):
        run = self.research_run(error=Failure(code="research_questions_blocked", message="offen"))
        write_json(self.root / "studio/job.json", {"id": "r", "action": "research", "status": "blocked",
                                                   "started_at": "2026-09-01T10:00:00+00:00", "run": run})
        with self.started():
            self.app.start("example", {"action": "assistant", "message": "Kürzer bitte"})
        # Each lane parks in its own file (2026-10-02); paused_job.json is the single slot of older Studios.
        self.assertEqual(json.loads((self.root / "studio/paused_research.json").read_text(encoding="utf-8"))["id"], "r")
        chat = json.loads((self.root / "studio/job.json").read_text(encoding="utf-8"))
        write_json(self.root / "studio/job.json", {**chat, "status": "completed"})
        self.app.workers.clear()
        detail = self.app.detail("example")
        self.assertEqual((detail["job"]["id"], detail["main_job"]["action"]), ("r", "assistant"))
        self.assertEqual(detail["job"]["stop"]["code"], "research_questions_blocked")
        # A newer finished audio job does not hide the paused run either.
        audio_id = "a" * 32
        write_json(self.root / "studio/audio_jobs" / (audio_id + ".json"), {"id": audio_id, "episode": "ep_001",
                   "status": "completed", "started_at": "2026-09-02T10:00:00+00:00", "run": None})
        self.assertEqual(self.app.detail("example")["job"]["id"], "r")
        # Resuming the parked run takes it back into the job record, which keeps the run from the start.
        with self.started():
            resumed = self.app.start("example", {"action": "resume", "run_id": "run_r"})
        self.assertFalse((self.root / "studio/paused_research.json").exists())
        self.assertEqual(resumed["run"]["run_id"], "run_r")
        self.assertTrue((self.root / "studio/stderr" / (resumed["id"] + ".log")).is_file())

    def test_a_new_run_of_the_same_lane_replaces_what_was_parked(self):
        run = self.research_run(error=Failure(code="review_disagreement", message="Einwand"))
        write_json(self.root / "studio/paused_job.json", {"id": "r", "action": "research", "status": "blocked", "run": run})
        with self.started():
            self.app.start("example", {"action": "research"})
        self.assertFalse((self.root / "studio/paused_job.json").exists())

    def script_run(self, run_id="run_s", status="blocked", error=None):
        run = RunManifest(run_id=run_id, kind="script", status=status, project_hash="p", input_hash="i",
                          stages={"review": StageRecord(status=status, attempts=1, error=error)})
        write_yaml(manifest_path(self.root, run_id).parent / "run_manifest.yaml", run.model_dump(mode="json"))
        return run.model_dump(mode="json")

    def test_a_parked_run_of_one_lane_is_never_displaced_by_another_lanes_stop(self):
        """2026-10-02: one paused_job.json slot; a later stop of another lane parked over a stopped research run,
        whose stop card and scheduled resume then disappeared."""
        research = self.research_run(error=Failure(code="research_questions_blocked", message="offen"))
        write_json(self.root / "studio/job.json", {"id": "r", "action": "research", "status": "blocked",
                   "finished_at": "2026-09-01T10:00:00+00:00", "run": research})
        with self.started():
            self.app.start("example", {"action": "assistant", "message": "Kürzer bitte"})
        script = self.script_run(error=Failure(code="script_review_failed", message="Einwände"))
        write_json(self.root / "studio/job.json", {"id": "s", "action": "script", "status": "blocked",
                   "finished_at": "2026-09-02T10:00:00+00:00", "run": script})
        self.app.workers.clear()
        with self.started():
            check = self.app.start("example", {"action": "check"})
        parked = {path.name: json.loads(path.read_text(encoding="utf-8"))["id"]
                  for path in (self.root / "studio").glob("paused_*.json")}
        self.assertEqual(parked, {"paused_research.json": "r", "paused_script.json": "s"})
        write_json(self.root / "studio/job.json", {**check, "status": "completed"})
        self.app.workers.clear()
        detail = self.app.detail("example")
        self.assertEqual(detail["job"]["id"], "s", "the newest stop is the project's job")
        self.assertEqual(sorted(job["id"] for job in detail["parked_jobs"]), ["r", "s"])
        # The single slot of older Studios is still read.
        old = self.research_run(run_id="run_old", status="waiting_for_quota",
                                error=Failure(code="subscriptions_exhausted", message="leer"))
        (self.root / "studio/paused_research.json").unlink()
        write_json(self.root / "studio/paused_job.json", {"id": "o", "action": "research", "status": "waiting_for_quota",
                   "retry_at": "2026-01-01T00:00:00+00:00", "run": old})
        self.assertEqual(sorted(job["id"] for job in self.app.detail("example")["parked_jobs"]), ["o", "s"])
        self.assertEqual(self.app.due_resumes(), [("example", "run_old", 0)])

    def test_a_transient_technical_stop_resumes_by_itself_after_a_pause_three_times_at_most(self):
        """2026-10-02: about 186 resumes by hand against 8 automatic ones; only quota waits resumed by themselves."""
        from podcast_automate.subscriptions import parse_iso
        stopped = "2026-09-01T10:00:00+00:00"
        base = parse_iso(stopped).timestamp()
        job = {"id": "t", "action": "resume", "status": "failed", "finished_at": stopped,
               "run": self.research_run(status="failed", error=Failure(code="timeout", message="Zeitlimit"))}
        write_json(self.root / "studio/job.json", job)
        shown = self.app.job(self.root)
        self.assertEqual((shown["auto_resume_kind"], shown["auto_resume_at"]), ("transient", "2026-09-01T10:10:00+00:00"))
        self.assertEqual(self.app.due_resumes(base + 599), [])
        self.assertEqual(self.app.due_resumes(base + 600), [("example", "run_r", 0)])
        write_json(self.root / "studio/job.json", {**job, "auto_resume_count": 2})
        self.assertEqual(self.app.job(self.root)["auto_resume_at"], "2026-09-01T11:30:00+00:00")
        write_json(self.root / "studio/job.json", {**job, "auto_resume_count": 3})
        self.assertTrue(self.app.job(self.root)["auto_resume_exhausted"])
        self.assertEqual(self.app.due_resumes(base + 86400), [])
        # Never for a decision, a limit, a login or a stop the user made.
        for code, status, manifest in (("research_questions_blocked", "blocked", "blocked"),
                                       ("research_budget_exhausted", "blocked", "blocked"),
                                       ("authentication_required", "failed", "failed"),
                                       ("interrupted", "interrupted", "pending")):
            with self.subTest(code=code):
                run = self.research_run(status=manifest, error=Failure(code=code, message="x"))
                write_json(self.root / "studio/job.json", {**job, "status": status, "run": run})
                self.assertNotIn("auto_resume_at", self.app.job(self.root))
                self.assertEqual(self.app.due_resumes(base + 86400), [])
        # A due one resumes once the project is free, and the attempt is counted.
        write_json(self.root / "studio/job.json", {**job, "run": self.research_run(
            status="failed", error=Failure(code="stall", message="still"))})
        with project_lock(self.root):
            self.assertEqual(self.app.resume_due(base + 600), [])
        with self.started():
            self.assertEqual(self.app.resume_due(base + 600), ["example"])
        self.assertEqual(json.loads((self.root / "studio/job.json").read_text(encoding="utf-8"))["auto_resume_count"], 1)

    def running_research(self, job_id):
        run = RunManifest(run_id="run_e", kind="research", status="running", project_hash="p", input_hash="i",
                          stages={"dossier": StageRecord(status="running", attempts=1)})
        write_yaml(manifest_path(self.root, "run_e").parent / "run_manifest.yaml", run.model_dump(mode="json"))
        write_json(self.root / "studio/job.json", {"id": job_id, "action": "resume", "status": "running",
                   "started_at": "2026-09-01T10:00:00+00:00", "run": run.model_dump(mode="json")})

    def test_a_worker_that_outlived_its_studio_runs_elsewhere_and_is_stopped_by_its_recorded_identity(self):
        """2026-10-02: a busy lock was written as "interrupted" on every poll; "Fortsetzen" met the busy project and
        "Anhalten" found no job."""
        from podcast_automate.studio import record_worker
        job_id = "c" * 32
        self.running_research(job_id)
        before = (self.root / "studio/job.json").read_bytes()
        with project_lock(self.root):
            # Without a record of its worker, the held project lock is the sign that it runs.
            shown = self.app.job(self.root)
            self.assertEqual((shown["status"], shown["external"], shown["external_stoppable"]), ("running", True, False))
            self.assertEqual(self.request("/api/projects/example/stop", {})[0], 400)
        self.assertEqual((self.root / "studio/job.json").read_bytes(), before)
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: process.kill() if process.poll() is None else None)
        record_worker(self.root, job_id, process)
        shown = self.app.job(self.root)
        self.assertEqual((shown["status"], shown["external_stoppable"]), ("running", True))
        self.assertEqual((self.root / "studio/job.json").read_bytes(), before)
        status, body, _ = self.request("/api/projects/example/stop", {})
        self.assertEqual(status, 200, body)
        process.wait(timeout=10)
        self.assertEqual(self.app.job(self.root)["status"], "interrupted")
        saved = RunManifest.model_validate(read_yaml(manifest_path(self.root, "run_e").parent / "run_manifest.yaml"))
        self.assertEqual(saved.status, "pending")

    def test_the_workers_own_identity_in_its_job_file_counts_without_the_studios_record(self):
        """An October review leftover, fixed 2026-11-14: the worker names itself with its pid and its creation time as
        ISO text (studio_worker.process_started_at), which worker_identity skipped, so only the Studio's own record
        (studio/workers/) told a live worker from a reused process id."""
        from datetime import datetime, timezone
        import psutil
        job_id = "b" * 32
        self.running_research(job_id)
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: process.kill() if process.poll() is None else None)
        created = datetime.fromtimestamp(psutil.Process(process.pid).create_time(), timezone.utc).isoformat()
        job = read_json(self.root / "studio/job.json")
        write_json(self.root / "studio/job.json", {**job, "pid": process.pid, "started_process_at": created})
        shown = self.app.job(self.root)
        self.assertEqual((shown["status"], shown.get("external_stoppable")), ("running", True))
        # The same pid with a start long before is a later process that reused it: the worker has ended.
        write_json(self.root / "studio/job.json", {**job, "pid": process.pid, "started_process_at": "2020-01-01T00:00:00+00:00"})
        self.assertEqual(self.app.job(self.root)["status"], "interrupted")

    def test_a_recorded_worker_that_ended_is_interrupted_once_the_project_is_free(self):
        from podcast_automate.studio import record_worker
        job_id = "d" * 32
        self.running_research(job_id)
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1)"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        record_worker(self.root, job_id, process)
        process.wait(timeout=10)
        with project_lock(self.root):
            # Another process holds the project: shown as interrupted, written once the lock is free.
            self.assertEqual(self.app.job(self.root)["status"], "interrupted")
            self.assertEqual(json.loads((self.root / "studio/job.json").read_text(encoding="utf-8"))["status"], "running")
        self.assertEqual(self.app.job(self.root)["status"], "interrupted")
        self.assertEqual(json.loads((self.root / "studio/job.json").read_text(encoding="utf-8"))["status"], "interrupted")

    def test_old_status_locks_and_worker_records_are_swept_with_the_logs(self):
        studio = self.root / "studio"
        current, finished = "e" * 32, "f" * 32
        write_json(studio / "job.json", {"id": current, "status": "running"})
        old = time.time() - 7200
        files = [studio / f".status-{current}.lock", studio / f".status-{finished}.lock",
                 studio / "workers" / f"{finished}.json", studio / "stderr" / f"{finished}.log"]
        for path in files:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"")
            os.utime(path, (old, old))
        self.app.stderr_file(self.root, "0" * 32)
        self.assertEqual([path.exists() for path in files], [True, False, False, False])

    def test_a_vanished_worker_resets_its_run_and_reports_its_last_error_output(self):
        run = RunManifest(run_id="run_v", kind="research", status="running", project_hash="p", input_hash="i",
                          stages={"dossier": StageRecord(status="running", attempts=1)})
        write_yaml(manifest_path(self.root, "run_v").parent / "run_manifest.yaml", run.model_dump(mode="json"))
        job_id = "b" * 32
        write_json(self.root / "studio/job.json", {"id": job_id, "action": "resume", "status": "running",
                   "started_at": "2026-09-01T10:00:00+00:00", "run": run.model_dump(mode="json")})
        log = self.root / "studio/stderr" / (job_id + ".log")
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(f'Traceback (most recent call last):\n  File "{self.root / "x.py"}", line 1\nImportError: kaputt\n',
                       encoding="utf-8")
        job = self.app.job(self.root)
        self.assertEqual(job["status"], "interrupted")
        self.assertIn("unerwartet beendet", job["message"])
        self.assertIn("ImportError: kaputt", job["stop"]["crash_detail"])
        self.assertNotIn(str(self.root), job["stop"]["crash_detail"])
        saved = RunManifest.model_validate(read_yaml(manifest_path(self.root, "run_v").parent / "run_manifest.yaml"))
        self.assertEqual((saved.status, saved.stages["dossier"].status), ("pending", "pending"))

    def test_the_heartbeat_counts_the_chapter_file_the_audio_worker_writes_per_segment(self):
        run = RunManifest(run_id="run_a", kind="episode_audio", status="running", project_hash="p", input_hash="i",
                          stages={"synthesis": StageRecord(status="running")})
        work = manifest_path(self.root, "run_a").parent
        write_yaml(work / "run_manifest.yaml", run.model_dump(mode="json"))
        nested = work / "synthesis/ch_001/tts_progress.json"
        write_json(work / "progress.json", {"status": "synthesis", "chapter": 1, "chapters": 2, "completed_segments": 0,
                   "total_segments": 10, "chapter_progress": nested.relative_to(self.root).as_posix()})
        write_json(nested, {"status": "rendering", "completed": 4, "total": 6})
        old = time.time() - 900
        os.utime(work / "progress.json", (old, old))
        write_json(self.root / "studio/job.json", {"id": "q", "action": "audio", "status": "running",
                   "started_at": "2026-01-01T00:00:00+00:00", "run": run.model_dump(mode="json")})
        worker = Mock()
        worker.poll.return_value = None
        self.app.workers[self.root] = (worker, False)
        job = self.app.job(self.root)
        self.assertLess(job["heartbeat_age_seconds"], 60)
        self.assertEqual((job["progress"]["completed_segments"], job["progress"]["tts_status"]), (4, "rendering"))

    def test_the_conversation_limit_is_raised_by_an_explicit_approval(self):
        from podcast_automate.studio import chat_limits
        # A raise must lie above the current limit, which starts at the project's research allowance.
        raised = self.config.research_limits.model_calls + 50
        self.assertEqual(self.request("/api/projects/example/approve", {"kind": "chat_calls", "model_calls": raised})[0], 200)
        self.assertEqual(chat_limits(self.root, self.config.research_limits).model_calls, raised)
        self.assertEqual(self.request("/api/projects/example/approve", {"kind": "chat_calls", "model_calls": 100})[0], 400)
        self.assertEqual(json.loads(self.request("/api/projects/example")[1])["chat_budget"]["limit"], raised)

    def test_named_diagnostics_open_as_text_and_nothing_else_does(self):
        receipt = self.root / "runs/run_x/failures/dossier_1.txt"
        receipt.parent.mkdir(parents=True)
        receipt.write_text("Traceback: Fehler", encoding="utf-8")
        status, body, headers = self.request("/api/projects/example/file?path=runs/run_x/failures/dossier_1.txt")
        self.assertEqual((status, body.decode("utf-8")), (200, "Traceback: Fehler"))
        self.assertTrue(headers["Content-Type"].startswith("text/plain"))
        for path in ("project.yaml", "runs/../project.yaml", "runs/../studio/job.json", "studio/job.json"):
            self.assertEqual(self.request("/api/projects/example/file?path=" + path)[0], 404, path)

    def test_downloads_read_past_the_lock_only_while_this_studio_runs_a_text_job(self):
        write_json(self.root / "studio/job.json", {"id": "r", "action": "research", "status": "running", "run": None})
        worker = Mock()
        worker.poll.return_value = None
        self.app.workers[self.root] = (worker, False)
        self.assertTrue(self.app.own_text_job(self.root))
        write_json(self.root / "studio/job.json", {"id": "q", "action": "audio", "status": "running", "run": None})
        self.assertFalse(self.app.own_text_job(self.root), "a Qwen run writes the exports it would read")
        worker.poll.return_value = 0
        write_json(self.root / "studio/job.json", {"id": "r", "action": "research", "status": "running", "run": None})
        self.assertFalse(self.app.own_text_job(self.root))

    def test_sending_an_unanswered_message_again_replaces_it(self):
        write_json(self.root / "studio/chat.json", [{"role": "user", "message": "Kürzer"}])
        proposal = BriefProposal(message="Gern.", topic="Titel", central_question="Warum?", prior_knowledge="",
                                 depth_request="Tief", focus_questions=[], excluded_topics=[])
        with patch("podcast_automate.studio_worker.CodexAdapter.structured", return_value=(proposal, {})):
            perform(self.root, {"action": "assistant", "message": "Kürzer", "text": {}})
        chat = json.loads((self.root / "studio/chat.json").read_text(encoding="utf-8"))
        self.assertEqual([row["role"] for row in chat], ["user", "assistant"])


class ReportMergeTests(unittest.TestCase):
    """``retained_episode_reports`` keeps an entry only while it judges the text on disk."""

    def test_stale_and_foreign_entries_are_dropped_and_legacy_entries_inherit_the_run(self):
        from podcast_automate.script_artifacts import retained_episode_reports
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        write_yaml(root / "episodes/ep_001/script.yaml", example_script().model_dump())
        current = file_hash(root / "episodes/ep_001/script.yaml")
        previous = {"run_id": "run_legacy", "episodes": {
            "ep_001": {"script_sha256": current, "model_review": {"limitations": ["kept"]}},
            "ep_002": {"script_sha256": "stale", "run_id": "run_old"},
            "ep_003": {"script_sha256": current, "run_id": "run_old"},
            "../ep_001": {"script_sha256": current}}}
        self.assertEqual(retained_episode_reports(root, previous, {"ep_003"}), {
            "ep_001": {"script_sha256": current, "model_review": {"limitations": ["kept"]}, "run_id": "run_legacy"}})
        self.assertEqual(retained_episode_reports(root, {"episodes": "not a map"}, set()), {})
        self.assertEqual(retained_episode_reports(root, None, set()), {})


class PublishedReportTests(fixtures.ScriptProjectCase):
    """``reports/script_quality.yaml`` speaks for every published episode, not only the last run's."""

    def two_episode_model(self, prompt, output_type, directory, **kwargs):
        value, metadata = self.model(prompt, output_type, directory, **kwargs)
        if output_type is SeriesPlan:
            second = value.episodes[0].model_copy(deep=True)
            second.episode_id, second.title = "ep_002", "Further consequences"
            value.episodes.append(second)
        return value, metadata

    def test_revising_one_episode_keeps_the_other_episodes_report_entries(self):
        from podcast_automate.studio_scripts import review_notes
        report = self.root / "reports/script_quality.yaml"
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.two_episode_model):
            first = run_script(self.root)
            self.assertEqual(first.status, "completed")
            complete = read_yaml(report)
            second = run_script(self.root, revise="ep_002", feedback="Clarify the consequence")
            self.assertEqual(second.status, "completed")
        self.assertEqual({key: value["run_id"] for key, value in complete["episodes"].items()},
                         {"ep_001": first.run_id, "ep_002": first.run_id})
        partial = read_yaml(report)
        self.assertEqual(partial["run_id"], second.run_id)
        self.assertEqual(sorted(partial["episodes"]), ["ep_001", "ep_002"])
        self.assertEqual(partial["episodes"]["ep_001"], complete["episodes"]["ep_001"])
        self.assertEqual(partial["episodes"]["ep_002"]["run_id"], second.run_id)
        self.assertEqual(partial["episodes"]["ep_001"]["model_review"]["limitations"],
                         ["A fixture is not a real editorial review."])
        self.assertIn("advisories", partial["episodes"]["ep_001"])
        # The Studio's reading panel takes its notes from exactly this entry.
        notes = review_notes(partial["episodes"]["ep_001"])
        self.assertEqual(notes, review_notes(complete["episodes"]["ep_001"]))
        self.assertEqual(notes["script_review"], ["A fixture is not a real editorial review."])
        self.assertEqual(partial["episodes"]["ep_001"]["script_sha256"], file_hash(self.root / "episodes/ep_001/script.yaml"))
        # The revise run's publish record hashes the merged report it wrote.
        self.assertEqual(second.stages["publish"].outputs["reports/script_quality.yaml"], file_hash(report))

    def test_unowned_probe_rows_are_reported_at_series_level(self):
        gap = "How is the bias term of an overloaded expert updated?"
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.model):
            planned = run_script(self.root, plan_only=True)
            work = manifest_path(self.root, planned.run_id).parent
            probes = work / "gap_probes.json"
            rows = json.loads(probes.read_text(encoding="utf-8")) if probes.exists() else []
            rows.append({"gap_id": "gap_seeded", "text": gap, "status": "hits_unowned", "owner_episodes": [],
                         "hits": [{"reference": "src_unused#sec_001", "score": 2, "preview": "An unused section."}]})
            write_json(probes, rows)
            completed = run_script(self.root, resume=True, approved_plan_hash=outline_hash(work))
        self.assertEqual(completed.status, "completed")
        quality = read_yaml(self.root / "reports/script_quality.yaml")
        self.assertEqual(quality["gap_probes_unowned"], [
            {"gap_id": "gap_seeded", "text": gap, "status": "hits_unowned", "references": ["src_unused#sec_001"]}])


class OverviewJobTests(unittest.TestCase):
    def test_a_project_card_gets_short_question_rows_with_what_its_decisions_count(self):
        # 2026-10-01: the full rows made the project list 2 MB, read again on every poll.
        from podcast_automate.studio import overview_job
        row = {"id": "t1", "question": "Q?", "kind": "synthesis", "status": "blocked", "outcome": "prerequisite_block",
               "depends_on": ["t0"], "accepted_gap": None, "retries": 1, "auto_retries": 2, "retry_requested": True,
               "findings": [{"id": "f", "statement": "x" * 5000}], "sources": [{"id": "s"}], "support": [{}],
               "advice": {"key": "1.2", "recommendation": "retry", "diagnosis": "x" * 2000, "sources": [{}]}}
        job = {"status": "blocked", "progress": {"phase": "research", "research_questions": {"phase": "blocked", "closed": 3,
                                                                                                "questions": [row]}}}
        card = overview_job(job)["progress"]["research_questions"]
        self.assertEqual(card["closed"], 3)
        self.assertEqual(card["questions"][0], {key: row[key] for key in (
            "id", "question", "kind", "status", "outcome", "depends_on", "accepted_gap", "retries", "auto_retries",
            "retry_requested")} | {"advice": {"key": "1.2", "recommendation": "retry"}})
        self.assertIn("findings", job["progress"]["research_questions"]["questions"][0], "the project page keeps whole rows")
        self.assertIsNone(overview_job(None))

    def test_a_card_keeps_the_hint_and_limit_its_one_click_step_adopts(self):
        # 2026-10-08: the card's "Empfehlungen übernehmen" sends each retry with the advisor's hint, as the page does;
        # a raise recommendation names the limit the decision card sizes.
        from podcast_automate.studio import overview_job
        rows = [{"id": "t1", "status": "blocked", "advice": {"key": "0.1", "recommendation": "retry", "hint": "Read Patze, ch. 3.",
                                                             "diagnosis": "x" * 2000}},
                {"id": "t2", "status": "blocked", "advice": {"key": "0.0", "recommendation": "raise_limit", "limit": "sources"}}]
        job = {"status": "blocked", "progress": {"research_questions": {"questions": rows}}}
        advice = [row["advice"] for row in overview_job(job)["progress"]["research_questions"]["questions"]]
        self.assertEqual(advice, [{"key": "0.1", "recommendation": "retry", "hint": "Read Patze, ch. 3."},
                                  {"key": "0.0", "recommendation": "raise_limit", "limit": "sources"}])


class InterfaceLanguageTests(unittest.TestCase):
    """D-152: the Studio speaks German or English, chosen for the workspace or taken from the browser. A workspace that
    had projects before the choice existed stays German; a request without Accept-Language is answered in German."""
    setUp = StudioHttpTests.setUp
    request = StudioHttpTests.request

    def locale(self, accept=None):
        status, body, headers = self.request("/locale.js", headers={"Accept-Language": accept} if accept else None)
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertTrue(text.startswith("const STUDIO_LOCALE=") and text.endswith(";\n"), text[:80])
        return json.loads(text[len("const STUDIO_LOCALE="):-2]), headers

    def started(self):
        process = Mock(stdin=io.StringIO())
        process.stdin.close = Mock()
        process.poll.return_value = None
        return patch("podcast_automate.studio.subprocess.Popen", return_value=process)

    def choose(self, value, accept=None):
        status, body, _ = self.request("/api/ui-language", {"ui_language": value},
                                       {"Accept-Language": accept} if accept else None)
        return status, json.loads(body)

    def test_the_page_gets_its_language_and_catalog_from_locale_js(self):
        # The example project is older than the choice (D-152): German, whatever the browser asks for.
        old = datetime(2026, 9, 20, tzinfo=timezone.utc).timestamp()
        os.utime(self.root / "project.yaml", (old, old))
        data, headers = self.locale("en-US,en;q=0.9")
        self.assertEqual((data["setting"], data["language"], data["catalog"]["nav.step.brief"]),
                         ("de", "de", "Auftrag"))
        self.assertTrue(headers["Content-Type"].startswith("text/javascript"))
        self.assertEqual((headers["Cache-Control"], headers["Vary"]), ("no-store", "Accept-Language"))
        self.assertEqual(self.choose("auto"), (200, {"ui_language": "auto", "language": "de"}))
        for accept, language in (("en-US,en;q=0.9", "en"), (None, "de"), ("fr-FR,de;q=0.5,en;q=0.4", "de"),
                                 ("fr-FR", "en"), ("de;q=0.2,en;q=0.8", "en")):
            with self.subTest(accept=accept):
                data, _ = self.locale(accept)
                self.assertEqual((data["setting"], data["language"]), ("auto", language))
                self.assertEqual(data["catalog"]["nav.step.brief"], {"en": "Brief", "de": "Auftrag"}[language])

    def test_the_choice_is_a_protected_workspace_setting_outside_the_settings_draft(self):
        status, _, _ = self.request("/api/ui-language", {"ui_language": "en"}, {"X-Studio-Token": "stale"})
        self.assertEqual(status, 403)
        status, body = self.choose("fr")
        self.assertEqual((status, body["code"]), (400, "invalid_request"))
        self.assertFalse((self.workspace / ".studio/ui.json").exists())
        self.assertEqual(self.choose("en", "de-DE"), (200, {"ui_language": "en", "language": "en"}))
        self.assertEqual(read_json(self.workspace / ".studio/ui.json"), {"ui_language": "en"})
        self.assertEqual(self.locale("de-DE")[0]["language"], "en", "a saved choice beats the browser")
        self.assertFalse((self.workspace / "projects" / ".studio-settings.json").exists(),
                         "the workspace settings stay unsaved, so projects keep their own values")
        self.assertEqual(json.loads(self.request("/api/bootstrap")[1])["ui_language"], {"setting": "en", "language": "en"})

    def test_errors_name_the_language_of_their_message(self):
        self.choose("auto")
        english = {"Accept-Language": "en-US"}
        status, body, _ = self.request("/api/projects/example/start", {"action": "dance"}, english)
        self.assertEqual((status, json.loads(body)), (400, {"error": "Unknown work step.", "code": "invalid_action",
                                                            "message_language": "en"}))
        status, body, _ = self.request("/api/projects/example/start", {"action": "dance"})
        self.assertEqual(json.loads(body), {"error": "Unbekannter Arbeitsschritt.", "code": "invalid_action",
                                            "message_language": "de"})
        # A pipeline module's message keeps its German; the page shows it under the technical details.
        status, body, _ = self.request("/api/projects/example/remove_attachment", {"id": "missing"}, english)
        self.assertEqual((json.loads(body)["code"], json.loads(body)["message_language"]), ("invalid_attachment", "de"))

    def test_a_stop_the_studio_wrote_reads_in_the_language_of_whoever_reads_it(self):
        write_json(self.root / "studio/job.json", {"id": "owned", "status": "running", "action": "assistant"})
        record_interruption(self.root, expected_job_id="owned")
        saved = read_json(self.root / "studio/job.json")
        self.assertEqual((saved["message"], saved["message_key"]),
                         ("Angehalten. Fertige Arbeit bleibt gespeichert.", "server.job.stopped"))
        self.choose("auto")
        job = json.loads(self.request("/api/projects/example", headers={"Accept-Language": "en"})[1])["job"]
        self.assertEqual((job["message"], job["message_language"], job["stop"]["message"], job["stop"]["message_language"]),
                         ("Stopped. Finished work stays saved.", "en", "Stopped. Finished work stays saved.", "en"))
        self.assertEqual(json.loads(self.request("/api/projects/example")[1])["job"]["stop"]["message"],
                         "Angehalten. Fertige Arbeit bleibt gespeichert.")
        # Once a later writer replaced the message, the key no longer speaks for it.
        write_json(self.root / "studio/job.json", {**saved, "message": "Der Lauf hielt an."})
        job = json.loads(self.request("/api/projects/example", headers={"Accept-Language": "en"})[1])["job"]
        self.assertEqual((job["stop"]["message"], job["stop"]["message_language"]), ("Der Lauf hielt an.", "de"))

    def test_a_budget_stop_names_the_limit_it_reached(self):
        run = StudioStopTests.research_run(self, error=Failure(code="research_budget_exhausted",
            message="Limit von 48 Rechercherunden erreicht.", details={"limit": "search_rounds"}))
        write_json(self.root / "studio/job.json", {"id": "r", "action": "research", "status": "blocked", "run": run})
        self.assertEqual(self.app.job(self.root)["stop"]["limit"], "search_rounds")
        older = StudioStopTests.research_run(self, error=Failure(code="research_budget_exhausted",
            message="Limit von 48 Rechercherunden erreicht."))
        write_json(self.root / "studio/job.json", {"id": "r", "action": "research", "status": "blocked", "run": older})
        self.assertNotIn("limit", self.app.job(self.root)["stop"], "an older run leaves the page to its message")

    def test_a_worker_writes_in_the_language_its_job_was_started_in(self):
        self.choose("auto")
        with self.started() as popen:
            status, body, _ = self.request("/api/projects/example/start", {"action": "check"}, {"Accept-Language": "en"})
            self.assertEqual(status, 200, body)
            self.assertEqual(json.loads(popen.return_value.stdin.getvalue())["ui_language"], "en")
        self.assertEqual(read_json(self.root / "studio/job.json")["ui_language"], "en")
        self.app.workers.clear()
        # A resume the scheduler starts, without a request, takes the language of the job it resumes.
        run = StudioStopTests.research_run(self, error=Failure(code="timeout", message="Zeitlimit."))
        write_json(self.root / "studio/job.json", {"id": "r", "action": "research", "status": "failed", "run": run,
                                                   "ui_language": "en"})
        with self.started() as popen:
            resumed = self.app.start("example", {"action": "resume", "run_id": "run_r"})
            self.assertEqual(json.loads(popen.return_value.stdin.getvalue())["ui_language"], "en")
        self.assertEqual(resumed["ui_language"], "en")
        self.app.workers.clear()
        # An explicit choice beats the browser; a job started outside a request without a language of its own uses it.
        self.choose("de")
        with self.started() as popen:
            self.request("/api/projects/example/start", {"action": "check"}, {"Accept-Language": "en"})
            self.assertEqual(json.loads(popen.return_value.stdin.getvalue())["ui_language"], "de")
        self.app.workers.clear()

    def test_a_queued_recording_keeps_the_language_of_its_approval(self):
        from podcast_automate import studio_text
        with studio_text.using("en"):
            self.app.enqueue_audio(self.root, "ep_001", {"action": "audio", "episode": "ep_001", "api_key": "secret"})
        row = read_json(self.root / "studio/audio_queue.json")[0]
        self.assertEqual((row["data"]["ui_language"], "api_key" in row["data"]), ("en", False))
        # Why it did not start reads in the reader's language where the Studio wrote it, in German otherwise.
        from podcast_automate.studio import queue_view, stored_message
        refused = stored_message({**row, "error_code": "script_edited"}, studio_text.t("server.audio.script_changed"), "error")
        with studio_text.using("en"):
            self.assertEqual(queue_view([refused])[0] | {"queued_at": None}, {
                "episode": "ep_001", "position": 1, "queued_at": None, "error": "The script has changed in the meantime. "
                "Please read it again.", "error_code": "script_edited", "error_language": "en"})
            self.assertEqual(queue_view([{**row, "error": "Kapitel fehlt.", "error_code": "invalid_script"}])[0]["error_language"],
                             "de")


if __name__ == "__main__":
    unittest.main()
