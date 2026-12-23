import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from podcast_automate.cli import main
from podcast_automate.errors import AppError
from podcast_automate.models import SCHEMAS
from podcast_automate.research_models import RESEARCH_SCHEMAS
from podcast_automate.script_models import SCRIPT_SCHEMAS


class CliTests(unittest.TestCase):
    def invoke(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(list(args))
        return code, json.loads(output.getvalue())

    def test_init_status_and_exported_schemas(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = str(Path(temporary) / "Projekt ä")
            code, data = self.invoke("init", root, "--topic", "Lernen", "--json")
            self.assertEqual(code, 0)
            self.assertIsNone(data["project"]["target_total_minutes"])
            code, data = self.invoke("status", root, "--json")
            self.assertEqual(data["status"], "not_started")
            schemas = Path(temporary) / "schemas"
            code, _ = self.invoke("schemas", str(schemas), "--json")
            self.assertEqual(code, 0)
            # The project, research and script contracts and the series review; the teaching design's and the dialogue
            # polish's went with the writing prompt (D-184).
            self.assertEqual(len(list(schemas.glob("*.schema.json"))),
                             len(SCHEMAS | RESEARCH_SCHEMAS | SCRIPT_SCHEMAS) + 1)
            self.assertTrue((schemas / "series_review.schema.json").is_file())
            self.assertFalse((schemas / "teaching_plan_repair.schema.json").exists())

    def test_the_studio_opens_for_the_home_network_only_on_request(self):
        with patch("podcast_automate.studio.serve") as serve:
            self.assertEqual(main(["studio", ".", "--no-browser"]), 0)
            self.assertEqual(main(["studio", ".", "--no-browser", "--lan"]), 0)
        self.assertEqual([call.kwargs["lan"] for call in serve.call_args_list], [False, True])

    def test_doctor_can_skip_optional_local_tts_for_remote_audio(self):
        with patch("podcast_automate.cli.inspect", return_value={"ready": True, "checks": []}) as inspect:
            code, _ = self.invoke("doctor", "--skip-tts", "--json")
        self.assertEqual(code, 0)
        self.assertFalse(inspect.call_args.kwargs["include_tts"])

    def test_missing_codex_returns_persisted_blocked_state(self):
        with tempfile.TemporaryDirectory() as root:
            self.invoke("init", root, "--topic", "Thema", "--json")
            with patch("podcast_automate.runner.CodexAdapter.probe",
                       side_effect=AppError("Codex fehlt", code="codex_missing", status="blocked")):
                code, data = self.invoke("text-probe", root, "--json")
            self.assertEqual(code, 1)
            self.assertEqual(data["status"], "blocked")
            _, data = self.invoke("status", root, "--json")
            self.assertEqual(data["run"]["stages"]["codex_probe"]["error"]["code"], "codex_missing")

    def test_a_quota_pause_exits_with_2_also_when_it_is_raised_or_pauses_a_series_review(self):
        """OPERATIONS, Exit codes: 2 for a quota pause. Until 2026-11-14 a pause raised outside a run (the one model call
        of pla publish-kit) and a series review that paused both exited with 1."""
        from podcast_automate.models import RunManifest
        with tempfile.TemporaryDirectory() as root:
            self.invoke("init", root, "--topic", "Thema", "--json")
            paused = AppError("Kein Abo hat gerade Kontingent.", code="subscriptions_exhausted", status="waiting_for_quota")
            for error, expected in ((paused, 2), (AppError("Fehlt.", code="missing_audio", status="blocked"), 1)):
                with self.subTest(status=error.status), \
                        patch("podcast_automate.publish_kit.build_publish_kit", side_effect=error):
                    code, data = self.invoke("publish-kit", root, "--episode", "ep_001", "--json")
                    self.assertEqual((code, data["status"]), (expected, error.status))
            for status, expected in (("waiting_for_quota", 2), ("blocked", 1), ("completed", 0)):
                review = RunManifest(run_id="run_review", kind="series_review", status=status, project_hash="p",
                                     input_hash="i", stages={})
                with self.subTest(review=status), \
                        patch("podcast_automate.scripting.run_series_review", return_value=review), \
                        patch("podcast_automate.scripting.series_review_target",
                              return_value={"script_run_id": "run_s", "report_mirrored": False}):
                    self.assertEqual(self.invoke("series-review", root, "--json")[0], expected)

    def test_series_review_runs_on_its_own_without_touching_the_reviewed_run(self):
        from podcast_automate.scripting import run_script
        from podcast_automate.storage import file_hash, read_yaml
        from tests import script_fixtures as fixtures
        fixture = fixtures.script_project(self)
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=fixture.model):
            script = run_script(fixture.root)
        self.assertEqual(script.status, "completed")
        work = fixture.root / "runs" / script.run_id
        before = {path.relative_to(work).as_posix(): file_hash(path)
                  for path in sorted(work.rglob("*")) if path.is_file()}
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=fixture.model):
            code, data = self.invoke("series-review", str(fixture.root), "--json")
        self.assertEqual(code, 0)
        self.assertEqual(data["status"], "completed")
        self.assertNotEqual(data["run_id"], script.run_id)
        # The reviewed run stays byte-identical; the verdict lands in its own run folder.
        self.assertEqual({path.relative_to(work).as_posix(): file_hash(path)
                          for path in sorted(work.rglob("*")) if path.is_file()}, before)
        report = json.loads((fixture.root / "runs" / data["run_id"] /
                             "series_review.json").read_text(encoding="utf-8"))["report"]
        self.assertEqual(report["status"], "passed")
        quality = read_yaml(fixture.root / "reports/script_quality.yaml")
        self.assertEqual(quality["series_review_run_id"], data["run_id"])
        self.assertTrue(quality["complete_series_review"])
        self.assertEqual(read_yaml(fixture.root / "runs" / data["run_id"] / "run_manifest.yaml")["kind"],
                         "series_review")
        self.assertEqual(json.loads((fixture.root / "runs/latest.json").read_text(encoding="utf-8")),
                         {"run_id": script.run_id})

    def test_series_review_keeps_the_latest_pointer_and_mirrors_only_the_published_run(self):
        from podcast_automate.scripting import run_script
        from podcast_automate.storage import read_yaml
        from tests import script_fixtures as fixtures
        fixture = fixtures.script_project(self)
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=fixture.model):
            first = run_script(fixture.root)
            second = run_script(fixture.root, revise="ep_001", feedback="Tighter.")
        self.assertEqual((first.status, second.status), ("completed", "completed"))
        report = fixture.root / "reports/script_quality.yaml"
        before = report.read_bytes()
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=fixture.model):
            code, data = self.invoke("series-review", str(fixture.root), "--run", first.run_id, "--json")
        self.assertEqual((code, data["status"], data["report_mirrored"], data["script_run_id"]),
                         (0, "completed", False, first.run_id))
        # The CLI's own messages are English since D-156; the fact asserted is the same.
        self.assertIn("is not the published state", data["message"])
        self.assertEqual(report.read_bytes(), before)
        review_run = fixture.root / "runs" / data["run_id"]
        verdict = json.loads((review_run / "series_review.json").read_text(encoding="utf-8"))["report"]
        self.assertEqual(verdict["status"], "passed")
        # The one call is charged to the review run's own budget.
        self.assertEqual(json.loads((review_run / "budget.json").read_text(encoding="utf-8"))["model_calls"], 1)
        # The latest-run pointer still names the script run, so status and resume dispatch on it.
        self.assertEqual(json.loads((fixture.root / "runs/latest.json").read_text(encoding="utf-8")),
                         {"run_id": second.run_id})
        code, state = self.invoke("status", str(fixture.root), "--json")
        self.assertEqual((code, state["run"]["run_id"], state["run"]["kind"]), (0, second.run_id, "script"))
        calls = len(fixture.calls)
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=fixture.model):
            code, resumed = self.invoke("resume", str(fixture.root), "--json")
        self.assertEqual((code, resumed["run"]["run_id"], resumed["run"]["status"]), (0, second.run_id, "completed"))
        self.assertEqual(len(fixture.calls), calls)
        # Without --run the published run is reviewed and that verdict reaches the report.
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=fixture.model):
            code, data = self.invoke("series-review", str(fixture.root), "--json")
        self.assertEqual((code, data["report_mirrored"], data["script_run_id"]), (0, True, second.run_id))
        self.assertIn("reports/script_quality.yaml", data["message"])
        quality = read_yaml(report)
        self.assertEqual((quality["series_review_run_id"], quality["run_id"]), (data["run_id"], second.run_id))
        self.assertEqual(json.loads((fixture.root / "runs/latest.json").read_text(encoding="utf-8")),
                         {"run_id": second.run_id})
        # A review run has nothing to resume; naming it explicitly is refused, not treated as a probe.
        calls = len(fixture.calls)
        code, refused = self.invoke("resume", str(fixture.root), "--run-id", data["run_id"], "--json")
        self.assertEqual((code, refused["code"]), (1, "invalid_run"))
        self.assertEqual(len(fixture.calls), calls)

    def test_research_and_resume_gate_the_plan_unless_the_flag_waives_it_at_the_start(self):
        from unittest.mock import Mock
        from podcast_automate.models import RunManifest
        from podcast_automate.storage import write_json, write_yaml
        with tempfile.TemporaryDirectory() as temporary:
            root = str(Path(temporary) / "Projekt")
            self.invoke("init", root, "--topic", "Thema", "--json")
            manifest = Mock(status="completed")
            manifest.model_dump.return_value = {"run_id": "run_r", "kind": "research", "status": "completed", "stages": {}}
            with patch("podcast_automate.cli.run_research", return_value=manifest) as research:
                self.assertEqual(self.invoke("research", root, "--json")[0], 0)
                self.assertEqual(research.call_args.kwargs["plan_review"], "required")
                self.assertEqual(self.invoke("research", root, "--approve-plan", "--json")[0], 0)
                self.assertEqual(research.call_args.kwargs["plan_review"], "auto")
                write_yaml(Path(root) / "runs/run_r/run_manifest.yaml", RunManifest(
                    run_id="run_r", kind="research", project_hash="0" * 64, input_hash="a" * 64, stages={}).model_dump(mode="json"))
                write_json(Path(root) / "runs/latest.json", {"run_id": "run_r"})
                self.assertEqual(self.invoke("resume", root, "--json")[0], 0)
                # A resume has no flag: only the request saved at the start can waive the gate.
                self.assertEqual((research.call_args.kwargs["resume"], research.call_args.kwargs["plan_review"]), (True, "required"))
            code, data = self.invoke("approve", root, "--research-plan", "--json")
            self.assertEqual((code, data["code"]), (1, "invalid_plan_approval"))
            self.assertIn("noch keinen Rechercheplan", data["message"])
            code, data = self.invoke("approve", root, "--max-tasks", "2", "--json")
            self.assertEqual((code, data["code"]), (1, "invalid_request"))
            # A higher source limit is its own explicit approval for the run.
            code, data = self.invoke("approve", root, "--sources", "200", "--json")
            self.assertEqual((code, data["budget_approval"]["sources"]), (0, 200))

    def test_the_openrouter_key_is_asked_for_hidden_and_never_taken_from_the_command_line(self):
        # A command line is visible in the process list and the shell history (2026-10-02).
        with tempfile.TemporaryDirectory() as root, \
                patch("podcast_automate.cli.run_script", side_effect=AssertionError("no run")), \
                patch("podcast_automate.cli.getpass.getpass", side_effect=AssertionError("no prompt")):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = main(["script", root, "--backend", "openrouter", "--api-key", "test-only-secret", "--json"])
            self.assertEqual((code, json.loads(output.getvalue())["code"]), (1, "invalid_request"))
            self.assertNotIn("test-only-secret", output.getvalue())
        with tempfile.TemporaryDirectory() as root:
            self.invoke("init", root, "--topic", "Thema", "--json")
            with patch("podcast_automate.cli.getpass.getpass", return_value="typed-key") as prompt, \
                    patch("podcast_automate.cli.run_script") as run:
                run.return_value.status = "completed"
                run.return_value.model_dump.return_value = {"run_id": "run_x", "kind": "script", "status": "completed",
                                                            "stages": {}}
                code, _ = self.invoke("script", root, "--backend", "openrouter", "--model", "vendor/model", "--api-key", "--json")
            self.assertEqual((code, prompt.call_count, run.call_args.kwargs["api_key"]), (0, 1, "typed-key"))
            # Research on Claude with the user's Anthropic key asks for that key, hidden, by its name (D-145).
            with patch("podcast_automate.cli.getpass.getpass", return_value="sk-ant-typed-key") as prompt, \
                    patch("podcast_automate.cli.run_research") as research:
                research.return_value.status = "completed"
                research.return_value.model_dump.return_value = {"run_id": "run_r", "kind": "research",
                                                                 "status": "completed", "stages": {}}
                code, _ = self.invoke("research", root, "--backend", "claude_api", "--api-key", "--json")
            self.assertEqual((code, research.call_args.kwargs["api_key"], research.call_args.kwargs["backend"]),
                             (0, "sk-ant-typed-key", "claude_api"))
            self.assertIn("Anthropic", prompt.call_args.args[0])

    def test_an_openrouter_key_alone_counts_as_text_access(self):
        """D-151: an OpenRouter model researches through the Perplexity search without a subscription; the Perplexity
        line stays informational. Scripts are written by Claude Code (D-184), so without it nothing is ready."""
        from podcast_automate.doctor import readiness, story_writer_check
        checks = [{"name": "python", "ok": True}, {"name": "codex_login", "ok": False}, {"name": "claude_login", "ok": False},
                  {"name": "claude_api", "ok": False}, {"name": "perplexity_search", "ok": False},
                  {"name": "openrouter_text", "ok": True}]
        self.assertTrue(readiness(checks))
        self.assertFalse(readiness([{**row, "ok": False} if row["name"] == "openrouter_text" else row for row in checks]))
        self.assertFalse(readiness([*checks, story_writer_check(checks)]))
        keyed = [{**row, "ok": True} if row["name"] == "claude_api" else row for row in checks]
        self.assertTrue(readiness([*keyed, story_writer_check(keyed)]))

    def test_redirected_output_is_utf8_whatever_the_systems_code_page(self):
        """Review 2026-12-23: on Windows a pipe has the ANSI code page, and a topic outside it ended `pla init --json` in a
        traceback after the project had been created."""
        import os
        import subprocess
        import sys
        topic = "Łódź → 東京"
        with tempfile.TemporaryDirectory() as temporary:
            environment = {**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}
            result = subprocess.run([sys.executable, "-m", "podcast_automate", "init", str(Path(temporary) / "projekt"),
                                     "--topic", topic, "--json"], capture_output=True, env=environment, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr[-500:])
        self.assertEqual(json.loads(result.stdout.decode("utf-8"))["project"]["topic"], topic)

    def test_a_new_project_uses_either_subscription_also_for_research(self):
        """`pla init` writes text_backend auto; `pla research` without --backend follows the project, as `pla script`
        does. A project from before, without the field, keeps Codex."""
        from podcast_automate.storage import read_yaml, write_yaml
        with tempfile.TemporaryDirectory() as root:
            _, data = self.invoke("init", root, "--topic", "Thema", "--json")
            self.assertEqual(data["project"]["text_backend"], "auto")
            with patch("podcast_automate.cli.run_research") as research:
                research.return_value.status = "completed"
                research.return_value.model_dump.return_value = {"run_id": "r", "kind": "research", "status": "completed",
                                                                 "stages": {}}
                self.invoke("research", root, "--json")
                self.assertEqual(research.call_args.kwargs["backend"], "auto")
                self.invoke("research", root, "--backend", "codex_cli", "--json")
                self.assertEqual(research.call_args.kwargs["backend"], "codex_cli")
                brief = read_yaml(Path(root) / "project.yaml")
                del brief["text_backend"]
                write_yaml(Path(root) / "project.yaml", brief)
                self.invoke("research", root, "--json")
                self.assertIsNone(research.call_args.kwargs["backend"])

    def test_quota_uses_the_projects_own_path_to_codex(self):
        from podcast_automate.storage import read_yaml, write_yaml
        with tempfile.TemporaryDirectory() as root:
            self.invoke("init", root, "--topic", "Thema", "--json")
            brief = read_yaml(Path(root) / "project.yaml")
            brief["runtime"]["codex_executable"] = "own-codex"
            write_yaml(Path(root) / "project.yaml", brief)
            overview = {"any_available": True, "any_usable": True, "lines": []}
            with patch("podcast_automate.subscriptions.quota_overview", return_value=overview) as quota:
                self.invoke("quota", root, "--json")
                self.invoke("quota", "--json")
        self.assertEqual([call.args[0].codex_executable for call in quota.call_args_list], ["own-codex", "codex"])

    def test_a_failed_approval_names_the_ones_already_saved(self):
        from podcast_automate.models import RunManifest
        from podcast_automate.storage import write_json, write_yaml
        with tempfile.TemporaryDirectory() as root:
            self.invoke("init", root, "--topic", "Thema", "--json")
            write_yaml(Path(root) / "runs/run_r/run_manifest.yaml", RunManifest(
                run_id="run_r", kind="research", project_hash="0" * 64, input_hash="a" * 64, stages={}).model_dump(mode="json"))
            write_json(Path(root) / "runs/latest.json", {"run_id": "run_r"})
            # A criterion that is no number stops before anything is saved.
            code, data = self.invoke("approve", root, "--sources", "200", "--access-gap", "task", "²",
                                     "--blocked-source", "https://example.org", "--json")
            self.assertEqual((code, data["code"]), (1, "invalid_request"))
            self.assertFalse((Path(root) / "runs/run_r/budget_approval.json").exists())
            code, data = self.invoke("approve", root, "--sources", "200", "--accept-gap", "no_such_task", "--json")
            self.assertEqual(code, 1)
            self.assertIn("budget_approval", data["message"])
            self.assertTrue((Path(root) / "runs/run_r/budget_approval.json").exists())

    def test_init_pins_the_qwen_revision_this_computer_uses(self):
        """2026-10-02: ``main`` never matched the commit the Qwen worker records, so every chapter failed after the
        GPU work. A new project takes the workspace's pinned commit, else the one the local model cache holds."""
        model = "Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice"
        pinned, cached = "a" * 40, "b" * 40
        with tempfile.TemporaryDirectory() as temporary:
            workspace, hub = Path(temporary) / "workspace", Path(temporary) / "hub"
            (workspace / "projects").mkdir(parents=True)
            with patch.dict("os.environ", {"HF_HUB_CACHE": str(hub)}), \
                    patch("podcast_automate.cli.Path.cwd", return_value=workspace):
                code, data = self.invoke("init", str(workspace / "projects/first"), "--topic", "Thema", "--json")
                self.assertEqual((code, data["project"]["runtime"]["tts_revision"]), (0, "main"))
                self.assertIn("runtime.tts_revision", data["message"])
                (hub / f"models--{model.replace('/', '--')}/snapshots" / cached).mkdir(parents=True)
                _, data = self.invoke("init", str(workspace / "projects/second"), "--topic", "Thema", "--json")
                self.assertEqual(data["project"]["runtime"]["tts_revision"], cached)
                self.assertNotIn("runtime.tts_revision", data["message"])
                (workspace / ".studio").mkdir()
                (workspace / ".studio/tts-runtime.json").write_text(json.dumps({"tts_revision": pinned}), encoding="utf-8")
                _, data = self.invoke("init", str(workspace / "projects/third"), "--topic", "Thema", "--json")
                self.assertEqual(data["project"]["runtime"]["tts_revision"], pinned)
                (workspace / ".studio/tts-runtime.json").unlink()
                # Without the Studio's file, the first sibling project with the same model names its commit.
                (hub / f"models--{model.replace('/', '--')}/snapshots" / cached).rmdir()
                _, data = self.invoke("init", str(workspace / "projects/fourth"), "--topic", "Thema", "--json")
                self.assertEqual(data["project"]["runtime"]["tts_revision"], cached)

    def test_the_help_of_every_command_is_english(self):
        """D-156: help texts, metavars and descriptions carry no German; pipeline messages are not part of it."""
        import argparse
        from podcast_automate.cli import build_parser
        parser = build_parser()
        commands = next(action for action in parser._actions if isinstance(action, argparse._SubParsersAction))
        self.assertGreaterEqual(len(commands.choices), 15)
        for name, command in {"pla": parser, **commands.choices}.items():
            with self.subTest(command=name):
                text = command.format_help()
                self.assertFalse(set(text) & set("äöüÄÖÜß„“"), text)
                for word in (" und ", " oder ", " für ", " nicht ", " des ", " Lauf"):
                    self.assertNotIn(word, text)

    def test_invalid_user_configuration_has_no_traceback(self):
        with tempfile.TemporaryDirectory() as root:
            code, data = self.invoke("init", root, "--topic", "   ", "--json")
            self.assertEqual(code, 1)
            self.assertEqual(data["code"], "invalid_configuration")


if __name__ == "__main__":
    unittest.main()
