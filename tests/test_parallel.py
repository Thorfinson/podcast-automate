import io
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from podcast_automate.episode_audio import run_episode_audio
from podcast_automate.errors import AppError
from podcast_automate.execution import run_episode_stage
from podcast_automate.models import ResearchLimits, TopicBrief
from podcast_automate.parallel_speech import LockedGeminiSpeech
from podcast_automate.research import reserve_call
from podcast_automate.runner import manifest_path, outputs_valid
from podcast_automate.script_models import ScriptReview, SeriesPlan
from podcast_automate.scripting import run_script
from podcast_automate.storage import (approval_hash, digest, file_hash, init_project, load_project, project_hash, project_lock,
                                      read_yaml, write_json, write_yaml)
from podcast_automate.studio import BriefProposal, Studio, audio_job_path
from podcast_automate.studio_worker import perform
from tests import script_fixtures as fixtures
from tests.script_fixtures import example_script
from tests.test_speech import response


from podcast_automate.speech import AudioChoice, selected_audio

REMOTE = AudioChoice(provider="openrouter_gemini_tts",
                     voices={"host_a": "Sadaltager", "host_b": "Aoede"}).model_dump()
ELEVEN = AudioChoice(provider="elevenlabs_tts",
                     voices={"host_a": "S87WJpstXs0Ge2ukRiXJ", "host_b": "VHYWoxffK1pFlM1dtRb0"}).model_dump()


class LockAndBudgetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_shared_audio_locks_block_writers_across_processes(self):
        code = "from pathlib import Path; from podcast_automate.storage import project_lock; import sys\nwith project_lock(Path(sys.argv[1]), shared=sys.argv[2]=='shared'): print('locked')"
        with project_lock(self.root, shared=True):
            shared = subprocess.run([sys.executable, "-c", code, str(self.root), "shared"], capture_output=True, timeout=10)
            writer = subprocess.run([sys.executable, "-c", code, str(self.root), "exclusive"], capture_output=True, timeout=10)
            self.assertEqual(shared.returncode, 0, shared.stderr)
            self.assertNotEqual(writer.returncode, 0)
        with project_lock(self.root):
            pass

    def test_parallel_reservations_never_reuse_call_numbers_or_exceed_limit(self):
        def reserve(_):
            try:
                return reserve_call(self.root, ResearchLimits(model_calls=5))
            except AppError as error:
                self.assertEqual(error.code, "research_budget_exhausted")
                return None
        with ThreadPoolExecutor(max_workers=8) as pool:
            numbers = list(pool.map(reserve, range(16)))
        self.assertEqual(sorted(n for n in numbers if n is not None), [1, 2, 3, 4, 5])
        self.assertEqual(json.loads((self.root / "budget.json").read_text())["model_calls"], 5)

    def test_stage_parallelism_is_bounded_and_result_order_is_stable(self):
        active = peak = 0
        mutex, barrier = threading.Lock(), threading.Barrier(3)
        entries = [SimpleNamespace(episode_id=f"ep_{i:03}") for i in range(6)]
        def action(entry):
            nonlocal active, peak
            with mutex:
                active += 1
                peak = max(peak, active)
            if entry in entries[:3]:
                barrier.wait(timeout=5)
            time.sleep(0.02)
            with mutex:
                active -= 1
            return [entry.episode_id]
        result = run_episode_stage(entries, action, workers=3, work=self.root, stage="story")
        self.assertEqual(peak, 3)
        self.assertEqual(result, [e.episode_id for e in entries])

    def test_every_call_of_a_parallel_stage_names_its_episode(self):
        from podcast_automate.call_activity import CALL_SUBJECT, CallActivity
        entries = [SimpleNamespace(episode_id=f"ep_{i:03}") for i in range(3)]

        def action(entry):
            directory = self.root / "calls" / ("call_" + entry.episode_id)
            directory.mkdir(parents=True)
            CallActivity(directory, "EpisodeScript", "model")
            return [directory / "activity.json"]
        for workers in (3, 1):
            paths = run_episode_stage(entries, action, workers=workers, work=self.root / str(workers), stage="story")
            subjects = [json.loads(path.read_text(encoding="utf-8"))["subject"] for path in paths]
            self.assertEqual(subjects, [entry.episode_id for entry in entries])
            for path in paths:
                path.unlink()
            for entry in entries:
                (self.root / "calls" / ("call_" + entry.episode_id)).rmdir()
        self.assertIsNone(CALL_SUBJECT.get(), "the sequential path restores the caller's context")

    def test_sequential_setting_keeps_one_task_at_a_time(self):
        seen = []
        entries = [SimpleNamespace(episode_id=f"ep_{i:03}") for i in range(3)]
        result = run_episode_stage(entries, lambda entry: seen.append(entry.episode_id) or [entry.episode_id],
                                   workers=1, work=self.root, stage="review")
        self.assertEqual(result, seen)
        self.assertEqual(seen, [e.episode_id for e in entries])

    def test_identical_concurrent_speech_requests_share_one_cached_result(self):
        def respond(*args, **kwargs):
            time.sleep(0.05)
            return response()
        with patch("podcast_automate.speech.build_opener") as build:
            build.return_value.open.side_effect = respond
            with ThreadPoolExecutor(max_workers=3) as pool:
                paths = list(pool.map(lambda _: LockedGeminiSpeech("test-key").synthesize(
                    "A shared example.", "Aoede", "de-DE", self.root), range(3)))
            self.assertEqual(build.return_value.open.call_count, 1)
        self.assertEqual(len(set(paths)), 1)
        self.assertEqual(json.loads(paths[0].with_suffix(".json").read_text())["sha256"], file_hash(paths[0]))


class StudioParallelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        # Resolved as Studio() resolves it: its workers and jobs are keyed by that form (an 8.3 TEMP differs).
        self.workspace = Path(self.temp.name).resolve()
        self.root = self.workspace / "projects/example"
        self.config = TopicBrief(topic="Example", voice_profile={"host_a": "Aiden", "host_b": "Vivian"})
        init_project(self.root, self.config)
        self.app = Studio(self.workspace)
        # The place limit of these tests: three, so a fourth approval shows the queue (production allows 30).
        limit = patch("podcast_automate.studio.MAX_PARALLEL", 3)
        limit.start()
        self.addCleanup(limit.stop)
        write_json(self.root / "studio/audio.json", REMOTE)
        write_json(self.root / "studio/execution.json", {"text": "parallel", "audio": "parallel"})
        for number in range(1, 5):
            folder = self.root / f"episodes/ep_{number:03}"
            script = example_script().model_copy(update={"episode_id": folder.name})
            write_yaml(folder / "script.yaml", script.model_dump())
            (folder / "script.md").write_text("Read this script.")

    def approval(self, episode):
        folder = self.root / "episodes" / episode
        return {"action": "audio", "episode": episode, "approve_audio": True,
            "script_hash": file_hash(folder / "script.yaml"), "readable_hash": file_hash(folder / "script.md"),
            "config_hash": project_hash(self.config),
            # The hash the Studio shows: the saved choice, with the expression layer a Gemini choice records.
            "audio_hash": digest(selected_audio(self.root, self.config).model_dump())}

    def process(self, *args, **kwargs):
        pipe = io.StringIO()
        pipe.close = Mock()
        process = Mock(stdin=pipe)
        process.poll.return_value = None
        return process

    def test_three_distinct_jobs_have_independent_receipts_and_key_only_in_stdin(self):
        self.app.key = "secret-for-test"
        with patch("podcast_automate.studio.subprocess.Popen", side_effect=self.process) as launch:
            jobs = [self.app.start("example", self.approval(f"ep_{n:03}")) for n in range(1, 4)]
            with self.assertRaises(AppError) as denied:
                self.app.start("example", self.approval("ep_001"))
            self.assertEqual(denied.exception.code, "episode_busy")
            # A fourth approval waits in the queue instead of being refused.
            self.assertTrue(self.app.start("example", self.approval("ep_004"))["queued"])
            self.assertEqual(launch.call_count, 3)
            self.assertNotIn(self.app.key, str(launch.call_args))
        detail = self.app.detail("example")
        self.assertEqual(len(detail["audio_jobs"]), 3)
        self.assertEqual(detail["audio_capacity"]["available"], 0)
        for job in jobs:
            payload = json.loads(self.app.audio_processes[job["id"]][0].stdin.getvalue())
            self.assertEqual(payload["audio_job_id"], job["id"])
            self.assertTrue(payload["parallel_remote"])
            self.assertEqual(payload["api_key"], self.app.key)
            self.assertEqual(json.loads(audio_job_path(self.root, job["id"]).read_text())["episode"], job["episode"])
        for path in self.root.rglob("*.json"):
            self.assertNotIn(self.app.key, path.read_text())

    def test_sequential_mode_and_local_work_keep_the_single_worker_guard(self):
        write_json(self.root / "studio/execution.json", {"text": "parallel", "audio": "sequential"})
        with patch("podcast_automate.studio.subprocess.Popen", side_effect=self.process):
            self.app.start("example", self.approval("ep_001"))
            # One place in sequential mode: the next approval waits its turn.
            self.assertEqual(self.app.start("example", self.approval("ep_002"))["position"], 1)
            with self.assertRaises(AppError):
                self.app.start("example", {"action": "research"})
            with self.assertRaises(AppError):
                self.app.idle(self.root)

    def test_approvals_beyond_the_free_places_wait_in_order_and_start_as_places_free(self):
        """2026-09-29: with three recordings running no further episode could be approved; now the approval waits
        in the project's queue and the scheduler starts it once a place is free, after checking it again."""
        self.app.key = "test-key"
        with patch("podcast_automate.studio.subprocess.Popen", side_effect=self.process) as launch:
            jobs = [self.app.start("example", self.approval(f"ep_{n:03}")) for n in (1, 2, 3)]
            queued = self.app.start("example", self.approval("ep_004"))
            self.assertEqual((queued["queued"], queued["position"], launch.call_count), (True, 1, 3))
            self.assertEqual(self.app.detail("example")["audio_queue"][0]["episode"], "ep_004")
            self.assertEqual(self.app.start_queued(), [], "no place is free yet")
            self.app.audio_processes[jobs[0]["id"]][0].poll.return_value = 0
            self.assertEqual(self.app.start_queued(), [("example", "ep_004")])
            self.assertEqual(launch.call_count, 4)
        self.assertEqual(self.app.detail("example")["audio_queue"], [])

    def test_a_queued_approval_that_no_longer_holds_waits_with_its_reason_and_can_be_removed(self):
        self.app.key = "test-key"
        with patch("podcast_automate.studio.subprocess.Popen", side_effect=self.process) as launch:
            jobs = [self.app.start("example", self.approval(f"ep_{n:03}")) for n in (1, 2, 3)]
            self.app.start("example", self.approval("ep_004"))
            (self.root / "episodes/ep_004/script.md").write_text("Edited after the approval.")
            self.app.audio_processes[jobs[0]["id"]][0].poll.return_value = 0
            self.assertEqual(self.app.start_queued(), [])
            self.assertEqual(launch.call_count, 3)
        row = self.app.detail("example")["audio_queue"][0]
        self.assertIn("Skript inzwischen geändert", row["error"])
        self.app.audio_queue("example", {"episode": "ep_004"})
        self.assertEqual(self.app.detail("example")["audio_queue"], [])

    def queue(self, *episodes):
        """Approved recordings that wait, as the Studio saves them, held so that nothing starts meanwhile."""
        self.app.audio_queue("example", {"hold": True})
        for episode in episodes:
            self.assertTrue(self.app.start("example", self.approval(episode))["queued"])
        self.app.audio_queue("example", {"hold": False})

    def test_an_episode_whose_folder_went_to_the_archive_stops_neither_its_queue_nor_another_projects(self):
        """Review 2026-12-23: a new outline's first episode moves the old series' folders to episodes/archive
        (script_artifacts.archive_other_series). A queued recording of one of them raised FileNotFoundError on every
        pass, so no recording of this or any later project started, and the page said „wartet auf einen Platz“."""
        self.app.key = "test-key"
        self.queue("ep_002", "ep_003")
        other = self.recording_project("later_project", REMOTE)
        write_json(self.workspace / "projects/later_project/studio/audio_queue.json",
                   [{"episode": "ep_001", "queued_at": "2026-12-01T00:00:00+00:00", "data": other}])
        (self.root / "episodes/archive/x").mkdir(parents=True)
        (self.root / "episodes/ep_002").replace(self.root / "episodes/archive/x/ep_002")
        with patch("podcast_automate.studio.subprocess.Popen", side_effect=self.process):
            self.assertEqual(self.app.start_queued(), [("example", "ep_003"), ("later_project", "ep_001")])
        row, = self.app.detail("example")["audio_queue"]
        self.assertEqual((row["episode"], row["error_code"]), ("ep_002", "unknown_episode"))

    def test_a_projects_broken_file_costs_a_scheduler_step_only_that_project(self):
        self.app.key = "test-key"
        other = self.recording_project("later_project", REMOTE)
        write_json(self.workspace / "projects/later_project/studio/audio_queue.json",
                   [{"episode": "ep_001", "queued_at": "2026-12-01T00:00:00+00:00", "data": other}])
        for name in ("audio_queue.json", "revision_queue.json", "job.json", "paused_script.json"):
            (self.root / "studio" / name).write_text("{broken", encoding="utf-8")
        write_json(self.root / "studio/allowances.json", {"fresh_attempts": 1, "extra_calls": 0})
        with patch("podcast_automate.studio.subprocess.Popen", side_effect=self.process), \
                self.assertLogs("podcast_automate.studio", "WARNING"):
            for step in (self.app.settle_jobs, self.app.resume_due, self.app.resume_after_login, self.app.apply_allowances,
                         self.app.start_revisions):
                self.assertFalse(step(), step.__name__)
            self.assertEqual(self.app.start_queued(), [("later_project", "ep_001")])

    def test_a_limit_saved_on_the_settings_page_leaves_every_waiting_approval_valid(self):
        """Review 2026-12-23: the limits hold for every project and were part of what an approval named, so saving one
        refused each waiting recording of the workspace with „Stimmen oder Auftrag geändert“."""
        self.app.key = "test-key"
        # As a Studio before saved it: bound to the whole brief. The next start of the Studio binds it anew.
        write_json(self.root / "studio/audio_queue.json", [{"episode": "ep_001", "queued_at": "2026-12-01T00:00:00+00:00",
                                                            "data": self.approval("ep_001")}])
        self.app.bind_queued_approvals()
        self.queue("ep_002")
        write_json(self.workspace / "projects/.studio-settings.json", {
            "research_limits": {**ResearchLimits().model_dump(), "model_calls": 1000}, "text_timeout_seconds": 3600})
        self.assertNotEqual(project_hash(load_project(self.root)), project_hash(self.config))
        with patch("podcast_automate.studio.subprocess.Popen", side_effect=self.process):
            self.assertEqual(self.app.start_queued(), [("example", "ep_001"), ("example", "ep_002")])
        for process, _, _ in self.app.audio_processes.values():
            # The worker checks the same: run_episode_audio takes it as the approved brief.
            self.assertEqual(json.loads(process.stdin.getvalue())["config_hash"], approval_hash(self.config))
        # A changed brief still refuses, for a page that names either hash.
        detail = self.app.detail("example")
        write_yaml(self.root / "project.yaml", self.config.model_copy(update={"topic": "Anderes"}).model_dump(mode="json"))
        for shown in ({"config_hash": detail["config_hash"]}, {"approval_config_hash": detail["approval_config_hash"]}):
            with self.subTest(shown=list(shown)), self.assertRaises(AppError) as refused:
                self.app.start("example", {**self.approval("ep_003"), **shown})
            self.assertEqual(refused.exception.code, "inputs_changed")

    def test_a_worker_that_does_not_start_leaves_the_approval_and_the_feedback_in_their_queues(self):
        """Review 2026-12-23: the row was removed before the worker started, so a failed start lost it."""
        self.app.key = "test-key"
        self.queue("ep_001")
        write_json(self.root / "studio/revision_queue.json", [{"episode": "ep_002", "queued_at": "2026-12-01T00:00:00+00:00",
                   "data": {"action": "revise", "episode": "ep_002", "message": "Mehr Beispiele. " * 40}}])
        with patch("podcast_automate.studio.subprocess.Popen", side_effect=OSError(8, "not enough memory")):
            self.assertEqual(self.app.start_queued(), [])
            self.assertEqual(self.app.start_revisions(), [])
        detail = self.app.detail("example")
        self.assertEqual([(row["episode"], row["error_code"]) for row in detail["audio_queue"]], [("ep_001", "worker_start")])
        row, = detail["revision_queue"]
        self.assertEqual((row["error_code"], row["message"]), ("worker_start", "Mehr Beispiele. " * 40))

    def test_workers_an_earlier_studio_left_running_take_their_places(self):
        """Review 2026-12-23: a Studio closed hard leaves its workers running, and the next one started queued
        recordings beside them, past ElevenLabs' three requests and with a second Qwen on the same graphics card."""
        self.app.key = self.app.elevenlabs_key = "test-key"
        write_json(self.root / "studio/audio.json", ELEVEN)
        for number, episode in enumerate(("ep_001", "ep_002", "ep_003"), 1):
            write_json(audio_job_path(self.root, f"{number:032x}"), {
                "id": f"{number:032x}", "action": "audio", "status": "running", "started_at": "2026-12-01T00:00:00+00:00",
                "episode": episode, "provider": "elevenlabs_tts", "run": None})
        other = self.project("renders_with_qwen")
        write_json(other / "studio/job.json", {"id": "f" * 32, "action": "audio", "status": "running", "run": None})
        workers = []

        def earlier(root, path):
            workers.append(self.process())
            return workers[-1]
        with patch.object(self.app, "external_worker", side_effect=earlier):
            self.app.note_earlier_workers()
        with patch("podcast_automate.studio.subprocess.Popen", side_effect=self.process) as launch:
            self.assertTrue(self.app.start("example", self.approval("ep_004"))["queued"])
            self.assertEqual(self.app.start_queued(), [])
            with self.assertRaises(AppError) as busy:
                self.app.start("example", self.approval("ep_001"))
            self.assertEqual(busy.exception.code, "episode_busy")
            self.assertEqual(self.app.detail("example")["audio_capacity"]["available"], 0)
            self.assertFalse(self.app.ready_to_start(self.project("a_third"), gpu=True))
            launch.assert_not_called()
            for worker in workers:
                worker.poll.return_value = 0
            self.assertTrue(self.app.ready_to_start(self.workspace / "projects/a_third", gpu=True))
            self.assertEqual(self.app.start_queued(), [("example", "ep_004")], "their places are free once they end")

    def test_quitting_starts_no_waiting_recording_in_the_place_it_frees(self):
        """Review 2026-12-23: the scheduler's pass after „Studio beenden“ gave the freed place to a queued recording,
        which the same quit then killed, its approval gone."""
        self.app.key = "test-key"
        with patch("podcast_automate.studio.subprocess.Popen", side_effect=self.process) as launch:
            for number in (1, 2, 3):
                self.app.start("example", self.approval(f"ep_{number:03}"))
            self.app.start("example", self.approval("ep_004"))
            self.app.stopping = True
            for process, _, _ in self.app.audio_processes.values():
                process.poll.return_value = 0
            self.assertEqual(self.app.start_queued(), [])
            self.assertFalse(self.app.ready_to_start(self.root))
            with self.assertRaises(AppError) as refused:
                self.app.start("example", self.approval("ep_001"))
        self.assertEqual((refused.exception.code, launch.call_count), ("studio_stopping", 3))
        self.assertEqual([row.get("waiting") for row in self.app.detail("example")["audio_queue"]], ["place"])

    def test_every_job_is_stopped_even_when_one_of_them_fails_to(self):
        self.app.key = "test-key"
        with patch("podcast_automate.studio.subprocess.Popen", side_effect=self.process):
            for number in (1, 2, 3):
                self.app.start("example", self.approval(f"ep_{number:03}"))
        asked = []

        def stop(project, job_id=None):
            asked.append(job_id)
            raise AppError("x", code=("no_active_job", "worker_stop", "no_active_job")[len(asked) - 1])
        with patch.object(self.app, "stop", side_effect=stop), self.assertLogs("podcast_automate.studio", "WARNING"), \
                self.assertRaises(AppError) as failed:
            self.app.stop_all()
        self.assertEqual((failed.exception.code, len(asked)), ("worker_stop", 3))

    def test_a_montage_only_approval_travels_to_the_worker_also_through_the_queue(self):
        self.app.key = "test-key"
        self.app.audio_queue("example", {"hold": True})
        self.app.start("example", {**self.approval("ep_001"), "montage_only": True})
        self.app.start("example", self.approval("ep_002"))
        self.app.audio_queue("example", {"hold": False})
        with patch("podcast_automate.studio.subprocess.Popen", side_effect=self.process):
            self.app.start_queued()
        sent = [json.loads(process.stdin.getvalue()) for process, _, _ in self.app.audio_processes.values()]
        self.assertEqual([(row["episode"], row.get("montage_only")) for row in sent], [("ep_001", True), ("ep_002", None)])
        with patch("podcast_automate.studio_worker.run_episode_audio") as recorded:
            for row in sent:
                perform(self.root, row)
        self.assertEqual([call.kwargs["keep_recorded_tags"] for call in recorded.call_args_list], [True, False])

    def test_a_held_queue_keeps_its_approvals_starts_nothing_and_can_be_reordered_and_emptied(self):
        """D-195, 2026-11-10: „alle freigeben“ clicked by mistake on Geld verstehen queued twelve recordings that could
        only be taken out one by one, and a row taken out loses its approval. Held, the queue keeps the approvals and
        starts none of them, a new approval joins it, its rows move, and it empties in one step."""
        self.app.key = "test-key"
        with patch("podcast_automate.studio.subprocess.Popen", side_effect=self.process) as launch:
            jobs = [self.app.start("example", self.approval(f"ep_{n:03}")) for n in (1, 2, 3)]
            self.app.start("example", self.approval("ep_004"))
            view = self.app.audio_queue("example", {"hold": True})
            self.assertEqual((view["audio_queue_held"], view["audio_queue"][0]["waiting"]), (True, "held"))
            detail = self.app.detail("example")
            self.assertEqual((detail["audio_queue_held"], detail["audio_queue"][0]["waiting"]), (True, "held"))
            self.app.audio_processes[jobs[0]["id"]][0].poll.return_value = 0
            self.assertEqual(self.app.start_queued(), [], "held, nothing starts though a place is free")
            # A free place, and yet a new approval joins the held queue instead of starting.
            joined = self.app.start("example", self.approval("ep_001"))
            self.assertEqual((joined["queued"], joined["held"], joined["position"], launch.call_count), (True, True, 2, 3))
            self.app.audio_queue("example", {"episode": "ep_001", "move": "up"})
            self.app.audio_queue("example", {"episode": "ep_001", "move": "up"})  # already first: stays
            self.app.audio_queue("example", {"episode": "ep_009", "move": "down"})  # not queued: nothing moves
            self.assertEqual([row["episode"] for row in self.app.detail("example")["audio_queue"]], ["ep_001", "ep_004"])
            for wrong in ({"episode": "ep_001", "move": "top"}, {"hold": "yes"}):
                with self.assertRaises(AppError) as refused:
                    self.app.audio_queue("example", wrong)
                self.assertEqual(refused.exception.code, "invalid_action")
            # Going on, the first in the new order takes the free place, and the rest waits as before.
            self.assertFalse(self.app.audio_queue("example", {"hold": False})["audio_queue_held"])
            self.assertEqual(self.app.start_queued(), [("example", "ep_001")])
            self.assertEqual(launch.call_count, 4)
        queued = self.app.detail("example")["audio_queue"]
        self.assertEqual([(row["episode"], row["waiting"]) for row in queued], [("ep_004", "place")])
        self.assertEqual(self.app.audio_queue("example", {"all": True}), {"audio_queue": [], "audio_queue_held": False})
        self.assertEqual(json.loads((self.root / "studio/audio_queue.json").read_text(encoding="utf-8")), [])

    def recording_project(self, name, choice):
        """A project in parallel mode with one read episode; returns the start request of its recording."""
        root = self.project(name)
        write_json(root / "studio/audio.json", choice)
        write_json(root / "studio/execution.json", {"text": "parallel", "audio": "parallel"})
        folder = root / "episodes/ep_001"
        write_yaml(folder / "script.yaml", example_script().model_copy(update={"episode_id": "ep_001"}).model_dump())
        (folder / "script.md").write_text("Read this script.")
        return {"action": "audio", "episode": "ep_001", "approve_audio": True,
                "script_hash": file_hash(folder / "script.yaml"), "readable_hash": file_hash(folder / "script.md"),
                "config_hash": project_hash(self.config), "audio_hash": digest(selected_audio(root, self.config).model_dump())}

    def test_elevenlabs_recordings_wait_at_the_plans_limit_across_projects_while_gemini_goes_on(self):
        """2026-11-06: ten ElevenLabs recordings on a plan of three requests at a time made 3.8 takes a minute where three
        alone made 7 to 8.8, and Orlagau's ep_010 stopped with elevenlabs_busy."""
        self.app.key = self.app.elevenlabs_key = "test-key"
        write_json(self.root / "studio/audio.json", ELEVEN)
        other = self.recording_project("other", ELEVEN)
        gemini = self.recording_project("speaks_gemini", REMOTE)
        with patch("podcast_automate.studio.MAX_PARALLEL", 30), \
                patch("podcast_automate.studio.subprocess.Popen", side_effect=self.process) as launch:
            jobs = [self.app.start("example", self.approval(f"ep_{n:03}")) for n in (1, 2, 3)]
            self.assertEqual(self.app.detail("example")["audio_capacity"], {"limit": 3, "active": 3, "available": 0})
            self.assertTrue(self.app.start("example", self.approval("ep_004"))["queued"])
            self.assertTrue(self.app.start("other", other)["queued"], "the plan counts across projects")
            self.assertEqual(self.app.detail("other")["audio_capacity"], {"limit": 3, "active": 3, "available": 0})
            self.assertEqual(launch.call_count, 3)
            self.assertEqual(self.app.start("speaks_gemini", gemini)["provider"], "openrouter_gemini_tts")
            self.assertEqual(launch.call_count, 4, "Gemini has no such limit")
            self.assertEqual(self.app.detail("speaks_gemini")["audio_capacity"]["available"], 30 - 4, "the Studio's own bound")
            self.assertEqual(self.app.start_queued(), [], "a Gemini recording running frees no ElevenLabs place")
            self.app.audio_processes[jobs[0]["id"]][0].poll.return_value = 0
            self.assertEqual(self.app.start_queued(), [("example", "ep_004")], "one place, in order, then full again")
            self.assertEqual(launch.call_count, 5)
            self.assertEqual(self.app.detail("other")["audio_queue"][0]["episode"], "ep_001")

    def test_the_podcasts_music_is_named_bound_to_the_approval_and_makes_older_recordings_outdated(self):
        """D-189: the page shows the music it approves, an approval names its hash, and a recording made without it is
        no longer current, so the episodes recorded before can be made again with it."""
        self.app.key = "test-key"
        folder = self.root / "exports/ep_001/run_old"
        folder.mkdir(parents=True)
        (folder / "audio.mp3").write_bytes(b"mp3")
        write_json(folder / "audio_report.json", {"ai_marking_embedded": True})
        choice = selected_audio(self.root, self.config)
        write_json(self.root / "episodes/ep_001/audio_latest.json", {
            "script_sha256": file_hash(self.root / "episodes/ep_001/script.yaml"), "voices": choice.voices,
            "audio_generation": choice.for_language(self.config.language).model_dump(),
            "parts": [{"part": 1, "audio": "exports/ep_001/run_old/audio.mp3", "duration_seconds": 60}]})
        row = lambda: next(e for e in self.app.detail("example")["episodes"] if e["script"]["episode_id"] == "ep_001")
        self.assertEqual((row()["audio_current"], self.app.detail("example")["music_hash"]), (True, ""))
        (self.root / "studio/music").mkdir(parents=True)
        (self.root / "studio/music/theme.mp3").write_bytes(b"theme")
        write_json(self.root / "studio/music.json", {
            "file": "studio/music/theme.mp3", "sha256": file_hash(self.root / "studio/music/theme.mp3"), "bpm": 120,
            "title": "Theme", "author": "Tester", "source": "https://example.org/theme", "license": "CC0"})
        detail = self.app.detail("example")
        self.assertEqual(detail["music"], {"title": "Theme", "author": "Tester", "source": "https://example.org/theme",
                                           "license": "CC0"})
        self.assertEqual((row()["audio_current"], row()["audio_stale"]), (False, ["music"]))
        with patch("podcast_automate.studio.subprocess.Popen", side_effect=self.process):
            with self.assertRaises(AppError) as before:
                self.app.start("example", self.approval("ep_001"))
            self.assertEqual(before.exception.code, "inputs_changed", "approved on a page without the music")
            job = self.app.start("example", {**self.approval("ep_001"), "music_hash": detail["music_hash"]})
        payload = json.loads(self.app.audio_processes[job["id"]][0].stdin.getvalue())
        self.assertEqual(payload["music_hash"], detail["music_hash"])
        # A file changed under its name is shown on the card and refuses the approval.
        (self.root / "studio/music/theme.mp3").write_bytes(b"other")
        self.assertEqual(self.app.detail("example")["music"]["code"], "music_changed")
        with self.assertRaises(AppError) as broken:
            self.app.start("example", {**self.approval("ep_002"), "music_hash": detail["music_hash"]})
        self.assertEqual(broken.exception.code, "music_changed")

    def stopped_recording(self, run_id, episode, provider):
        path = manifest_path(self.root, run_id)
        write_yaml(path, {"run_id": run_id, "kind": "episode_audio", "status": "blocked"})
        write_json(path.parent / "inputs.json", {"episode_id": episode, "audio_generation": {"provider": provider}})

    def test_a_stopped_elevenlabs_recording_resumed_without_a_free_place_waits_in_the_queue(self):
        self.app.key = self.app.elevenlabs_key = "test-key"
        write_json(self.root / "studio/audio.json", ELEVEN)
        self.stopped_recording("run_stopped", "ep_004", "elevenlabs_tts")
        self.stopped_recording("run_gemini", "ep_004", "openrouter_gemini_tts")
        resume = {"action": "resume", "run_id": "run_stopped", "episode": "ep_004"}
        with patch("podcast_automate.studio.subprocess.Popen", side_effect=self.process) as launch:
            jobs = [self.app.start("example", self.approval(f"ep_{n:03}")) for n in (1, 2, 3)]
            queued = self.app.start("example", resume)
            self.assertEqual((queued["queued"], queued["position"], launch.call_count), (True, 1, 3))
            self.assertEqual(self.app.detail("example")["audio_queue"][0]["episode"], "ep_004")
            self.assertEqual(self.app.start_queued(), [])
            # Another route's resume is refused as before, however full ElevenLabs is.
            with self.assertRaises(AppError) as full:
                self.app.start("example", {"action": "resume", "run_id": "run_gemini"})
            self.assertEqual(full.exception.code, "audio_capacity")
            self.app.audio_processes[jobs[0]["id"]][0].poll.return_value = 0
            self.assertEqual(self.app.start_queued(), [("example", "ep_004")])
            self.assertEqual(launch.call_count, 4)
        self.assertEqual(self.app.detail("example")["audio_queue"], [])
        job_id, (process, _, episode) = list(self.app.audio_processes.items())[-1]
        payload = json.loads(process.stdin.getvalue())
        self.assertEqual((episode, payload["action"], payload["run_id"], payload["audio_job_id"]),
                         ("ep_004", "resume", "run_stopped", job_id))
        self.assertEqual(json.loads(audio_job_path(self.root, job_id).read_text())["provider"], "elevenlabs_tts")

    def test_a_resume_with_a_free_place_starts_at_once_and_takes_its_row_out_of_the_queue(self):
        self.app.elevenlabs_key = "test-key"
        write_json(self.root / "studio/audio.json", ELEVEN)
        self.stopped_recording("run_stopped", "ep_004", "elevenlabs_tts")
        write_json(self.root / "studio/audio_queue.json", [{"episode": "ep_004", "queued_at": "2026-11-06T16:00:00+00:00",
                                                            "data": {"action": "resume", "run_id": "run_stopped"}}])
        with patch("podcast_automate.studio.subprocess.Popen", side_effect=self.process):
            job = self.app.start("example", {"action": "resume", "run_id": "run_stopped", "episode": "ep_004"})
        self.assertEqual((job["status"], self.app.detail("example")["audio_queue"]), ("running", []))

    def test_stopping_one_remote_job_does_not_stop_its_neighbor(self):
        with patch("podcast_automate.studio.subprocess.Popen", side_effect=self.process):
            first = self.app.start("example", self.approval("ep_001"))
            second = self.app.start("example", self.approval("ep_002"))
        process = self.app.audio_processes[first["id"]][0]
        process.wait.side_effect = lambda **kwargs: setattr(process.poll, "return_value", 0)
        def stopped(worker):
            worker.wait(timeout=1)
        with patch("podcast_automate.studio.stop_process_tree", side_effect=stopped), project_lock(self.root, shared=True):
            self.app.stop("example", first["id"])
        self.assertEqual(self.app.job(self.root, audio_job_id=first["id"])["status"], "interrupted")
        self.assertEqual(self.app.job(self.root, audio_job_id=second["id"])["status"], "running")
        self.app.audio_processes[second["id"]][0].wait.assert_not_called()

    def project(self, name):
        root = self.workspace / "projects" / name
        init_project(root, self.config)
        return root

    def local_audio(self, name):
        """A project with local Qwen voices and one approved episode; returns the start request."""
        root = self.project(name)
        local = AudioChoice(provider="qwen3_local", voices={"host_a": "Aiden", "host_b": "Vivian"}).model_dump()
        write_json(root / "studio/audio.json", local)
        folder = root / "episodes/ep_001"
        write_yaml(folder / "script.yaml", example_script().model_copy(update={"episode_id": "ep_001"}).model_dump())
        (folder / "script.md").write_text("Read this script.")
        return {"action": "audio", "episode": "ep_001", "approve_audio": True,
            "script_hash": file_hash(folder / "script.yaml"), "readable_hash": file_hash(folder / "script.md"),
            "config_hash": project_hash(self.config), "audio_hash": digest(local)}

    def test_projects_work_in_parallel_up_to_the_limit_with_one_main_job_each(self):
        from podcast_automate.studio import MAX_PROJECT_JOBS
        names = ["example", *(self.project(f"other_{n}").name for n in range(1, MAX_PROJECT_JOBS + 1))]
        with patch("podcast_automate.studio.subprocess.Popen", side_effect=self.process) as launch:
            for name in names[:MAX_PROJECT_JOBS]:
                self.app.start(name, {"action": "research"})
            self.assertEqual(launch.call_count, MAX_PROJECT_JOBS)
            # A project still runs one job at a time, and its own audio waits for its text work, in the queue.
            with self.assertRaises(AppError) as busy:
                self.app.start("example", {"action": "research"})
            self.assertEqual(busy.exception.code, "project_busy")
            self.assertTrue(self.app.start("example", self.approval("ep_001"))["queued"])
            with self.assertRaises(AppError) as full:
                self.app.start(names[-1], {"action": "research"})
            self.assertEqual(full.exception.code, "studio_capacity")
            self.assertEqual(launch.call_count, MAX_PROJECT_JOBS)
            # Every project owns its worker: stopping one leaves the others running, and its place is free.
            with patch("podcast_automate.studio.stop_process_tree",
                       side_effect=lambda worker: setattr(worker.poll, "return_value", 0)):
                self.app.stop("example")
            self.assertEqual(self.app.job(self.root)["status"], "interrupted")
            for name in names[1:MAX_PROJECT_JOBS]:
                self.assertEqual(self.app.job(self.app.root(name))["status"], "running")
            self.app.start(names[-1], {"action": "research"})
            self.assertEqual(launch.call_count, MAX_PROJECT_JOBS + 1)

    def test_local_qwen_uses_the_graphics_card_in_one_project_at_a_time(self):
        first, second = self.local_audio("qwen_a"), self.local_audio("qwen_b")
        with patch("podcast_automate.studio.subprocess.Popen", side_effect=self.process) as launch:
            self.app.start("qwen_a", first)
            with self.assertRaises(AppError) as denied:
                self.app.start("qwen_b", second)
            self.assertEqual(denied.exception.code, "gpu_busy")
            # Text work and Gemini audio in other projects do not need the graphics card.
            self.app.start("qwen_b", {"action": "research"})
            self.app.start("example", self.approval("ep_001"))
            self.assertEqual(launch.call_count, 3)

    def test_overview_delete_and_restore_preserve_every_project_artifact(self):
        marker = self.root / "episodes/ep_001/script.md"
        before = marker.read_bytes()
        self.assertEqual(self.app.overview()["projects"][0]["id"], "example")
        with self.assertRaises(AppError):
            self.app.delete("example", {})
        with project_lock(self.root, shared=True), self.assertRaises(AppError):
            self.app.delete("example", {"confirm_id": "example", "config_hash": project_hash(self.config)})
        result = self.app.delete("example", {"confirm_id": "example", "config_hash": project_hash(self.config)})
        self.assertFalse(marker.exists())
        self.assertEqual(self.app.overview()["projects"], [])
        self.assertEqual(len(self.app.overview()["trash"]), 1)
        self.app.restore({"trash_id": result["trash_id"]})
        self.assertEqual(marker.read_bytes(), before)
        self.assertEqual(self.app.overview()["trash"], [])

    def test_a_proposal_applies_its_brief_and_leaves_the_settings_to_their_page(self):
        """Since 2026-10-03 text model, audio and execution are the settings page's, for every project; a proposal
        from before, which still names them, applies its brief alone."""
        proposal = BriefProposal(message="Use this?", topic="Changed", central_question="Why?", prior_knowledge="",
            depth_request="Deep", focus_questions=[], excluded_topics=[], execution={"text": "sequential", "audio": "sequential"},
            text={"model": "gpt-5.5", "reasoning_effort": "low"}, audio_settings=REMOTE)
        row = {"role": "assistant", **proposal.model_dump()}
        write_json(self.root / "studio/chat.json", [row])
        detail = self.app.detail("example")
        request = {key: detail[key] for key in ("proposal_hash", "config_hash", "audio_hash", "execution_hash")}
        with self.assertRaises(AppError):
            self.app.apply_proposal("example", {**request, "proposal_hash": "stale"})
        self.assertEqual(read_yaml(self.root / "project.yaml")["topic"], "Example")
        self.app.apply_proposal("example", request)
        result = self.app.detail("example")
        self.assertEqual(read_yaml(self.root / "project.yaml")["topic"], "Changed")
        self.assertEqual((result["execution"], result["audio_settings"]), (detail["execution"], detail["audio_settings"]))
        self.assertEqual((result["text"]["model"], result["text"]["reasoning_effort"]), ("gpt-6.3-astra", "xhigh"),
                         "the saved choice, with the provider's defaults written out")
        self.assertTrue(result["proposal_applied"])
        self.assertFalse((self.root / "studio/job.json").exists())


class ParallelPipelineTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.script_project(self)
        self.root = self.fixture.root
        # The fake story agent without the fixture's draft writes both episodes from their length alone: host_b's line
        # is the same in both, host_a's differs (see model), so the two recordings share exactly one utterance.
        folder = self.root.parent / "filler_agent"
        folder.mkdir()
        agent = patch("podcast_automate.claude_code.claude_command", return_value=fixtures.fake_agent(folder))
        agent.start()
        self.addCleanup(agent.stop)

    def model(self, prompt, output_type, directory, **kwargs):
        result, metadata = self.fixture.model(prompt, output_type, directory, **kwargs)
        if output_type is SeriesPlan:
            # A second episode a little shorter, so the fake story agent gives its host_a a line of its own while
            # host_b's line is the same in both episodes.
            second = result.episodes[0].model_copy(deep=True)
            second.episode_id, second.target_minutes = "ep_002", 0.1
            result.episodes.append(second)
        return result, metadata

    def test_calls_overlap_within_stage_and_resume_keeps_saved_mode(self):
        write_json(self.root / "studio/execution.json", {"text": "parallel", "audio": "sequential"})
        barrier = threading.Barrier(2)
        def model(*args, **kwargs):
            # Each episode's script review waits for the other's: they are asked at the same time.
            if args[1] is ScriptReview:
                barrier.wait(timeout=5)
            return self.model(*args, **kwargs)
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=model):
            run = run_script(self.root)
        self.assertEqual(run.status, "completed", {k: v.error for k, v in run.stages.items() if v.error})
        work = manifest_path(self.root, run.run_id).parent
        self.assertEqual(json.loads((work / "script_request.json").read_text())["execution"]["text"], "parallel")
        self.assertEqual(len(list((work / "reviewed").glob("*.json"))), 2)
        # Both episodes were written by a story agent session of their own.
        self.assertEqual(sorted(path.parent.name for path in (work / "story").glob("*/session.json")), ["ep_001", "ep_002"])
        write_json(self.root / "studio/execution.json", {"text": "sequential", "audio": "sequential"})
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=AssertionError("No repeat calls")), \
                patch("podcast_automate.claude_code.claude_command", side_effect=AssertionError("No repeat session")):
            resumed = run_script(self.root, resume=True, run_id=run.run_id)
        self.assertEqual(resumed.status, "completed")
        self.assertTrue(all(outputs_valid(self.root, stage) for stage in resumed.stages.values()))

    def test_two_audio_pipelines_overlap_keep_approvals_and_resume_without_calls(self):
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.model):
            self.assertEqual(run_script(self.root).status, "completed")
        barrier = threading.Barrier(2)
        def audio(request, **kwargs):
            if json.loads(request.data)["voice"] == "Sadaltager":
                barrier.wait(timeout=5)
            return response()
        def assemble(script, paths, folder, **kwargs):
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "audio.mp3").write_bytes(b"test-audio")
            write_json(folder / "audio_report.json", {"duration_seconds": 3})
            return [folder / "audio.mp3", folder / "audio_report.json"]
        with patch("podcast_automate.speech.build_opener") as build, patch("podcast_automate.episode_audio.assemble", side_effect=assemble):
            build.return_value.open.side_effect = audio
            with ThreadPoolExecutor(max_workers=2) as pool:
                runs = list(pool.map(lambda episode: run_episode_audio(self.root, episode=episode, approve_audio=True,
                    audio_choice=REMOTE, api_key="test-key", parallel_remote=True), ["ep_001", "ep_002"]))
            self.assertEqual([run.status for run in runs], ["completed", "completed"])
            self.assertEqual(build.return_value.open.call_count, 3)  # shared second utterance reused
            build.return_value.open.side_effect = AssertionError("No new API call on resume")
            for run in runs:
                self.assertEqual(run_episode_audio(self.root, resume=True, run_id=run.run_id, parallel_remote=True).status, "completed")
        for episode in ("ep_001", "ep_002"):
            self.assertEqual(set(read_yaml(self.root / "episodes" / episode / "audio_review.yaml")["scripts"]), {episode})
            self.assertTrue((self.root / "episodes" / episode / "audio_latest.json").exists())


if __name__ == "__main__":
    unittest.main()
