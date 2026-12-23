import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from podcast_automate.cli import main
from podcast_automate.episode_audio import check_rows, run_episode_audio
from podcast_automate.errors import AppError
from podcast_automate.models import Chapter, EpisodeScript, TopicBrief
from podcast_automate.qwen_worker import spoken_settings
from podcast_automate.runner import manifest_path, outputs_valid, status
from podcast_automate.script_models import ScenePlan, SeriesPlan
from podcast_automate.scripting import run_script
from podcast_automate.speech import AudioChoice, PausePolicy
from podcast_automate.storage import approval_hash, digest, file_hash, project_hash, read_yaml, write_json, write_yaml
from tests import script_fixtures as fixtures
from tests.test_audio import tone


class EpisodeAudioTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.script_project(self)
        self.root = self.fixture.root
        self.calls, self.spoken = [], []
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.fixture.model):
            self.script_run = run_script(self.root, episode="ep_001")

    def synthesize(self, config, script, root, work, *, table=None, overrides=None):
        from podcast_automate.spoken_forms import SpokenForms, spoken_text
        self.calls.append(script.chapters[0].chapter_id)
        table = table if table is not None else SpokenForms()
        paths, rows = [], []
        for segment in script.segments:
            spoken = spoken_text(segment, table, overrides)
            self.spoken.append(spoken)
            path = root / "cache/audio" / f"{segment.segment_id}.wav"
            tone(path)
            paths.append(path)
            rows.append({"segment_id": segment.segment_id, "path": str(path), "sha256": file_hash(path),
                "settings": {"voice": config.voice_profile[segment.speaker_id], "text": segment.text,
                    **spoken_settings(segment.text, spoken),
                    "language": "German", "revision": config.runtime.tts_revision, "seed": config.runtime.seed,
                    "attention": config.runtime.tts_attention, "device": config.runtime.tts_device,
                    "model": config.runtime.tts_model}})
        write_json(work / "tts_report.json", {"segments": rows})
        return paths

    def legacy_rows(self, script):
        """Rows exactly as the worker wrote them before spoken forms existed: no spoken_text."""
        config, rows = self.fixture.config, []
        for segment in script.segments:
            path = self.root / "cache/audio" / f"{segment.segment_id}.wav"
            tone(path)
            rows.append({"segment_id": segment.segment_id, "path": str(path), "sha256": file_hash(path),
                "settings": {"voice": config.voice_profile[segment.speaker_id], "text": segment.text,
                    "language": "German", "revision": config.runtime.tts_revision, "seed": config.runtime.seed,
                    "attention": config.runtime.tts_attention, "device": config.runtime.tts_device,
                    "model": config.runtime.tts_model}})
        return {"segments": rows}

    def test_a_row_without_spoken_text_verifies_while_nothing_is_spoken_differently(self):
        # An audio run started before spoken forms existed resumes past its finished synthesis:
        # its rows carry no spoken_text, and none is expected while no form or override applies.
        from podcast_automate.spoken_forms import SpokenForms
        script = fixtures.example_script()
        report = self.legacy_rows(script)
        self.assertEqual(len(check_rows(self.root, script, report, self.fixture.config)), len(script.segments))
        table = SpokenForms(entries=[{"written": "model", "spoken": "Modell"}])
        with self.assertRaises(AppError) as caught:
            check_rows(self.root, script, report, self.fixture.config, table=table)
        self.assertEqual(caught.exception.code, "invalid_audio")
        # A row that carries a spoken form no table produces today is rejected as well.
        report["segments"][0]["settings"]["spoken_text"] = "Anders gesprochen."
        with self.assertRaises(AppError):
            check_rows(self.root, script, report, self.fixture.config)

    def test_requires_approval_of_unchanged_script_and_readable_view(self):
        with patch("podcast_automate.episode_audio.run_tts", side_effect=AssertionError("must not render")):
            with self.assertRaises(AppError) as caught:
                run_episode_audio(self.root, episode="ep_001")
            self.assertEqual(caught.exception.code, "audio_approval_required")
            path = self.root / "episodes/ep_001/script.md"
            path.write_text("A user changed the readable script", encoding="utf-8")
            with self.assertRaises(AppError) as caught:
                run_episode_audio(self.root, episode="ep_001", approve_audio=True)
            self.assertEqual(caught.exception.code, "script_edited")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    def test_cli_render_and_resume_keep_approval_text_and_voices(self):
        before = file_hash(self.root / "episodes/ep_001/script.yaml")
        with patch("podcast_automate.episode_audio.run_tts", side_effect=self.synthesize), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["audio", str(self.root), "--episode", "ep_001", "--approve-audio",
                                   "--approval-note", "Continue despite editorial reservations", "--json"]), 0)
            self.assertEqual(main(["resume", str(self.root), "--json"]), 0)
            path = manifest_path(self.root)
            saved = read_yaml(path)
            saved["audio_approved"] = False
            write_yaml(path, saved)
            receipt_hash = file_hash(path.parent / "approval.json")
            self.assertEqual(main(["resume", str(self.root), "--approve-audio",
                                   "--approval-note", "ok start now", "--json"]), 0)
            self.assertEqual(file_hash(path.parent / "approval.json"), receipt_hash)
            receipt = next((path.parent / "resume_approvals").glob("*.json"))
            self.assertEqual(json.loads(receipt.read_text())["authorization"], "ok start now")
        self.assertEqual(len(self.calls), 1)
        report = json.loads((self.root / "episodes/ep_001/audio_latest.json").read_text())
        self.assertEqual(before, report["script_sha256"])
        self.assertFalse(report["human_listening_reviewed"])
        transcript = (self.root / report["parts"][0]["audio"]).with_name("transcript.md").read_text(encoding="utf-8")
        # Behaviour change of 19 September 2026: a transcript names the speaking role or the
        # configured host name, never the voice preset. episode_framing.txt already said a
        # voice preset is not a host identity; the transcript now says the same.
        self.assertIn("**Host A:**", transcript)
        self.assertIn("**Host B:**", transcript)
        self.assertNotIn("**Aiden:**", transcript)
        self.assertNotIn("Technische Hörprobe", transcript)
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=AssertionError("no rewrite")):
            resumed = run_script(self.root, resume=True, run_id=self.script_run.run_id)
        self.assertEqual(resumed.status, "completed")
        self.assertTrue(read_yaml(self.root / "episodes/audio_review.yaml")["audio_approved"])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    def test_resume_reuses_finished_chapters_after_interruption(self):
        def two_chapters(prompt, output_type, directory, **kwargs):
            result, meta = self.fixture.model(prompt, output_type, directory, **kwargs)
            if output_type is SeriesPlan:
                result.episodes[0].scenes.append(ScenePlan(scene_id="scene_two", title="Second",
                    question="What follows?", purpose="synthesis", finding_ids=["f_energy"],
                    explanation_steps=["Apply the comparison."]))
            return result, meta
        # The story agent writes the episode in the outline's two chapters (D-184).
        draft = fixtures.example_script()
        draft.chapters.append(Chapter(chapter_id="scene_two", title="Second"))
        draft.segments[-1].scene_id = draft.segments[-1].chapter_id = "scene_two"
        agent = fixtures.fake_agent(Path(tempfile.mkdtemp(dir=self.root.parent)), draft)
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=two_chapters),                 patch("podcast_automate.claude_code.claude_command", return_value=agent):
            written = run_script(self.root, episode="ep_001")
        self.assertEqual(written.status, "completed", {k: v.error for k, v in written.stages.items() if v.error})

        def interrupted(config, script, root, work, **kwargs):
            if script.chapters[0].chapter_id == "scene_two":
                raise AppError("Interrupted", code="test_interrupt")
            return self.synthesize(config, script, root, work)
        with patch("podcast_automate.episode_audio.run_tts", side_effect=interrupted):
            first = run_episode_audio(self.root, episode="ep_001", approve_audio=True)
        self.assertEqual(first.status, "failed")
        first.audio_approved = False
        write_yaml(manifest_path(self.root, first.run_id), first.model_dump(mode="json"))
        with patch("podcast_automate.episode_audio.run_tts", side_effect=AssertionError("must stay paused")):
            with self.assertRaises(AppError) as caught:
                run_episode_audio(self.root, resume=True, run_id=first.run_id)
            self.assertEqual(caught.exception.code, "audio_approval_required")
            with patch("podcast_automate.episode_audio.digest", return_value="changed"):
                with self.assertRaises(AppError) as caught:
                    run_episode_audio(self.root, resume=True, run_id=first.run_id, approve_audio=True)
            self.assertEqual(caught.exception.code, "inputs_changed")
            self.assertFalse(read_yaml(manifest_path(self.root, first.run_id))["audio_approved"])
        with patch("podcast_automate.episode_audio.run_tts", side_effect=self.synthesize):
            second = run_episode_audio(self.root, resume=True, run_id=first.run_id, approve_audio=True)
        self.assertEqual(second.status, "completed")
        self.assertEqual(self.calls, ["scene_example", "scene_two"])
        self.assertTrue(all(outputs_valid(self.root, s) for s in second.stages.values()))

    def render(self, **kwargs):
        with patch("podcast_automate.episode_audio.run_tts", side_effect=self.synthesize):
            return run_episode_audio(self.root, episode="ep_001", approve_audio=True, **kwargs)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    def test_the_table_reaches_the_engine_while_the_transcript_keeps_the_script(self):
        write_json(self.root / "studio/spoken_forms.json", {"schema_version": "1.0",
            "entries": [{"written": "model", "spoken": "Modell"}]})
        run = self.render()
        self.assertEqual(run.status, "completed")
        self.assertTrue(any("Modell" in spoken for spoken in self.spoken))
        report = json.loads((self.root / "episodes/ep_001/audio_latest.json").read_text(encoding="utf-8"))
        self.assertEqual(report["pronunciation"]["applied"], {"model": 1})
        transcript = (self.root / report["parts"][0]["audio"]).with_name("transcript.md").read_text(encoding="utf-8")
        self.assertIn("What does this model compare?", transcript)
        self.assertNotIn("Modell", transcript)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    def test_one_override_costs_one_synthesis_and_reuses_the_saved_approval(self):
        self.assertEqual(self.render().status, "completed")
        decision = read_yaml(self.root / "episodes/ep_001/audio_review.yaml")
        write_yaml(self.root / "episodes/ep_001/audio_review.yaml",
                   {**decision, "spoken_overrides": {"seg_002": "Es bewertet Möglichkeiten."}})
        self.spoken.clear()
        # No fresh approval: the script hash and the voices are unchanged.
        with patch("podcast_automate.episode_audio.run_tts", side_effect=self.synthesize):
            second = run_episode_audio(self.root, episode="ep_001")
        self.assertEqual(second.status, "completed")
        self.assertIn("Es bewertet Möglichkeiten.", self.spoken)
        report = json.loads((self.root / "episodes/ep_001/audio_latest.json").read_text(encoding="utf-8"))
        self.assertEqual(report["spoken_overrides"], {"seg_002": "Es bewertet Möglichkeiten."})
        destination = (self.root / report["parts"][0]["audio"]).parent
        show_notes = (destination / "show_notes.md").read_text(encoding="utf-8")
        self.assertIn("seg_002", show_notes)
        self.assertIn("Aussprache-Hinweise", show_notes)
        # Show notes name the hosts by role or configured name; the voice presets are listed apart.
        self.assertIn("Hörfassung mit Host A und Host B.", show_notes)
        self.assertIn("Stimmen: Aiden (Host A) und Vivian (Host B).", show_notes)
        self.assertNotIn("Hörfassung mit Aiden", show_notes)
        self.assertIn("Stimmen: Aiden (Host A) und Vivian (Host B).", (destination / "README.md").read_text(encoding="utf-8"))
        self.assertIn("Unklar", (destination / "listening_sheet.md").read_text(encoding="utf-8"))
        # The audio decision keeps the operator's overrides across the run that used them.
        self.assertEqual(read_yaml(self.root / "episodes/ep_001/audio_review.yaml")["spoken_overrides"],
                         {"seg_002": "Es bewertet Möglichkeiten."})

    def revise(self, text):
        """Revise the episode so its second segment says ``text`` under the id it had."""
        draft = fixtures.example_script()
        draft.segments[1].text = text
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.fixture.model), \
                patch("podcast_automate.claude_code.claude_command",
                      return_value=fixtures.fake_agent(self.root.parent, draft)):
            run = run_script(self.root, revise="ep_001", feedback="Fix the direction of the score.")
        self.assertEqual(run.status, "completed")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    def test_a_spoken_form_made_for_the_old_sentence_is_not_spoken_for_the_revised_one(self):
        """2026-12-23: a revision keeps segment ids, and the form set for a segment won by its id alone: the recording
        of the corrected sentence spoke the old one, while the script, the transcript and the approval showed the
        new."""
        path = self.root / "episodes/ep_001/audio_review.yaml"
        old, form = fixtures.example_script().segments[1].text, "Here a lower skohr is a better fit."
        revised = "It scores possibilities. Here a higher score represents a better fit."
        for texts in ({"seg_002": old}, None):
            with self.subTest(texts=texts):
                self.assertEqual(self.render().status, "completed")
                decision = {key: value for key, value in read_yaml(path).items() if not key.startswith("spoken_")}
                write_yaml(path, {**decision, "spoken_overrides": {"seg_002": form},
                                  **({"spoken_override_texts": texts} if texts else {})})
                self.spoken.clear()
                self.assertEqual(self.render().status, "completed")
                self.assertIn(form, self.spoken, "it is spoken for the sentence it was made for")
                self.assertEqual(read_yaml(path)["spoken_override_texts"], {"seg_002": old},
                                 "a form stored without its text gets it with the recording")
                if not texts:
                    # As an earlier version left it: no text, and a decision that still names the old script.
                    write_yaml(path, {key: value for key, value in read_yaml(path).items() if key != "spoken_override_texts"})
                self.revise(revised)
                self.spoken.clear()
                run = self.render()
                self.assertEqual(run.status, "completed")
                self.assertIn(revised, self.spoken)
                self.assertNotIn(form, self.spoken)
                report = json.loads((self.root / "episodes/ep_001/audio_latest.json").read_text(encoding="utf-8"))
                self.assertEqual((report["spoken_overrides"], report["stale_spoken_overrides"]),
                                 ({}, {"seg_002": {"spoken": form, "text": old if texts else None}}))
                notes = (self.root / report["parts"][0]["audio"]).with_name("show_notes.md").read_text(encoding="utf-8")
                self.assertNotIn(form, notes)
                self.assertEqual(read_yaml(path)["spoken_overrides"], {"seg_002": form}, "kept for a person to check")
                # Still stale after the decision names the revised script: a second recording does not speak it either.
                self.spoken.clear()
                self.assertEqual(self.render().status, "completed")
                self.assertNotIn(form, self.spoken)
                write_yaml(path, {key: value for key, value in read_yaml(path).items() if not key.startswith("spoken_")})
                self.revise(old)

    def test_new_limits_after_the_approval_do_not_refuse_it_and_another_voice_model_does(self):
        """The approval names the brief without its operational fields (storage.approval_hash, 2026-12-23)."""
        config = self.fixture.config
        limits = config.model_copy(update={"research_limits": config.research_limits.model_copy(update={"sources": 7})})
        sound = config.model_copy(update={"runtime": config.runtime.model_copy(update={"seed": config.runtime.seed + 1})})
        for brief, refused in ((config, False), (limits, False), (sound, True)):
            with self.subTest(refused=refused), patch("podcast_automate.episode_audio.execute_stages") as stages:
                asked = dict(episode="ep_001", approve_audio=True, expected_config_hash=approval_hash(brief))
                if refused:
                    with self.assertRaises(AppError) as stopped:
                        run_episode_audio(self.root, **asked)
                    self.assertEqual(stopped.exception.code, "script_edited")
                    stages.assert_not_called()
                else:
                    run_episode_audio(self.root, **asked)
                    stages.assert_called_once()

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    def test_a_changed_spoken_form_is_rejected_by_the_verifier(self):
        self.assertEqual(self.render().status, "completed")
        work = manifest_path(self.root, self.root and json.loads(
            (self.root / "episodes/ep_001/audio_latest.json").read_text(encoding="utf-8"))["run_id"]).parent
        report = json.loads((work / "tts_report.json").read_text(encoding="utf-8"))
        report["segments"][0]["settings"]["spoken_text"] = "Ein anderer Satz."
        write_json(work / "tts_report.json", report)
        from podcast_automate.episode_audio import check_rows
        from podcast_automate.errors import AppError as Error
        with self.assertRaises(Error) as caught:
            check_rows(self.root, EpisodeScript.model_validate(
                json.loads((work / "approved_script.json").read_text(encoding="utf-8"))),
                report, self.fixture.config)
        self.assertEqual(caught.exception.code, "invalid_audio")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    def test_a_legacy_approval_without_a_pause_policy_still_counts(self):
        from podcast_automate.speech import AudioChoice
        chosen = AudioChoice(voices=self.fixture.config.voice_profile).model_dump()
        self.assertEqual(self.render(audio_choice=chosen).status, "completed")
        decision = read_yaml(self.root / "episodes/ep_001/audio_review.yaml")
        legacy = {k: v for k, v in decision["audio_generation"].items() if k != "pauses"}
        write_yaml(self.root / "episodes/ep_001/audio_review.yaml", {**decision, "audio_generation": legacy})
        with patch("podcast_automate.episode_audio.run_tts", side_effect=self.synthesize):
            self.assertEqual(run_episode_audio(self.root, episode="ep_001",
                                               audio_choice=chosen).status, "completed")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    def test_a_default_pause_policy_is_stored_and_hashed_as_before_the_policy_existed(self):
        chosen = AudioChoice(voices=self.fixture.config.voice_profile)
        run = self.render(audio_choice=chosen.model_dump())
        self.assertEqual(run.status, "completed")
        inputs = json.loads((manifest_path(self.root, run.run_id).parent / "inputs.json").read_text(encoding="utf-8"))
        # The hashed record and the stored decision have the shape they had before pauses existed.
        self.assertEqual(inputs["audio_generation"], {"provider": "qwen3_local", "voices": chosen.voices})
        self.assertNotIn("pauses", read_yaml(self.root / "episodes/ep_001/audio_review.yaml")["audio_generation"])
        with patch("podcast_automate.episode_audio.run_tts", side_effect=AssertionError("cached synthesis")):
            self.assertEqual(run_episode_audio(self.root, resume=True, run_id=run.run_id).status, "completed")
        slower = chosen.model_copy(update={"pauses": PausePolicy(chapter_break_ms=1800)})
        self.assertEqual(self.render(audio_choice=slower.model_dump()).status, "completed")
        stored = read_yaml(self.root / "episodes/ep_001/audio_review.yaml")["audio_generation"]
        self.assertEqual(stored["pauses"]["chapter_break_ms"], 1800)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    def test_an_episode_is_one_mp3_whatever_its_length(self):
        """The user's rule, 2026-10-04: one episode is one MP3. Until then an episode over 30 minutes was split into
        parts (Ontologies: seven episodes of 33 to 37 minutes came in two). The montage gets the whole script and no
        length limit; the script check bounds an episode before the recording."""
        from podcast_automate import episode_audio as module
        calls, original = [], module.assemble

        def recording(script, paths, output, **kwargs):
            calls.append(([s.segment_id for s in script.segments], output, kwargs.get("max_seconds")))
            return original(script, paths, output, **kwargs)
        with patch("podcast_automate.episode_audio.assemble", side_effect=recording):
            run = self.render()
        self.assertEqual(run.status, "completed")
        script = EpisodeScript.model_validate(read_yaml(self.root / "episodes/ep_001/script.yaml"))
        # The run resolves its root once (AGENTS.md); an unresolved temp root differs on macOS (/var → /private/var)
        # and on Windows runners (8.3 short TEMP), which failed CI from 2026-11-01 to 11-09.
        destination = self.root.resolve() / "exports/ep_001" / run.run_id
        self.assertEqual(calls, [([s.segment_id for s in script.segments], destination, None)])
        report = json.loads((self.root / "episodes/ep_001/audio_latest.json").read_text(encoding="utf-8"))
        self.assertEqual([p["audio"] for p in report["parts"]], [f"exports/ep_001/{run.run_id}/audio.mp3"])
        self.assertEqual((destination / "playlist.m3u").read_text(encoding="utf-8"), "#EXTM3U\naudio.mp3\n")
        self.assertIn("[Folge anhören](audio.mp3)", (destination / "README.md").read_text(encoding="utf-8"))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    def test_an_english_podcast_exports_english_files_and_marks_its_mp3_in_english(self):
        """D-153 and D-154 (2026-10-07): the export of an English project is written in English, and its MP3 says in
        its tags, in English, that a model wrote the script and synthetic voices speak it."""
        from podcast_automate.audio import DIGITAL_SOURCE_TYPE, audio_info
        config = self.fixture.config.model_copy(update={"language": "en-US"})
        write_yaml(self.root / "project.yaml", config.model_dump(mode="json"))
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.fixture.model):
            self.assertEqual(run_script(self.root, episode="ep_001").status, "completed")

        def english(config, script, root, work, **kwargs):
            paths = self.synthesize(config, script, root, work, **kwargs)
            report = json.loads((work / "tts_report.json").read_text(encoding="utf-8"))
            for row in report["segments"]:
                row["settings"]["language"] = "English"
            write_json(work / "tts_report.json", report)
            return paths
        with patch("podcast_automate.episode_audio.run_tts", side_effect=english):
            run = run_episode_audio(self.root, episode="ep_001", approve_audio=True)
        self.assertEqual(run.status, "completed")
        destination = self.root / "exports/ep_001" / run.run_id
        notes = (destination / "show_notes.md").read_text(encoding="utf-8")
        self.assertIn("Audio version with Host A and Host B.\nVoices: Aiden (Host A) and Vivian (Host B).", notes)
        self.assertIn("\n## Chapters\n\n- 0:00 A concrete comparison\n", notes)
        self.assertIn("\n## Transparency note\n\nThis output is a source-bound synthesis.", notes)
        sheet = (destination / "listening_sheet.md").read_text(encoding="utf-8")
        self.assertIn("| Time | Chapter | Unclear | Attention lost | Pronunciation |", sheet)
        self.assertIn("\n## Transparency note\n", sheet)
        readme = (destination / "README.md").read_text(encoding="utf-8")
        self.assertIn("\nFirst audio version for listening review.\n", readme)
        self.assertIn("- [Listen to the episode](audio.mp3) – ", readme)
        tags = audio_info(destination / "audio.mp3")["format"]["tags"]
        self.assertEqual((tags["comment"], tags["DIGITAL_SOURCE_TYPE"], tags["AI_GENERATED"]),
                         ("AI-generated: script written by a language model, speech made with synthetic voices.",
                          DIGITAL_SOURCE_TYPE, "true"))
        for text in (notes, sheet, readme):
            for german in ("Kapitel", "Stimmen", "Hörprüfung", "Zeitmarken", "Folge"):
                self.assertNotIn(german, text)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    def test_a_german_export_readme_reads_as_before(self):
        """Pinned on 2026-10-07 before content_text.py (D-153): a German project's README.md byte for byte."""
        run = self.render()
        destination = self.root / "exports/ep_001" / run.run_id
        report = json.loads((self.root / "episodes/ep_001/audio_latest.json").read_text(encoding="utf-8"))
        minutes = report["parts"][0]["duration_seconds"] / 60
        self.assertEqual((destination / "README.md").read_text(encoding="utf-8"),
                         "# A model compares possibilities\n\nErste Audiofassung zur Hörprüfung.\n"
                         "Stimmen: Aiden (Host A) und Vivian (Host B).\n\n"
                         f"- [Folge anhören](audio.mp3) – {minutes:.2f} Minuten\n\n"
                         "Der gesamte freigegebene Text ist in Skriptreihenfolge enthalten.\n"
                         "Die technische Montage ersetzt keine Hörprüfung von Aussprache und Natürlichkeit.\n")

    def add_music(self):
        """The project's music, as studio/music.json names it (D-189): a beat of 20 seconds under studio/music/."""
        path = self.root / "studio/music/beat.wav"
        tone(path)
        tone(path.with_name("one.wav"))
        import wave
        with wave.open(str(path.with_name("one.wav")), "rb") as one, wave.open(str(path), "wb") as piece:
            piece.setparams(one.getparams())
            piece.writeframes(one.readframes(one.getnframes()) * 20)
        path.with_name("one.wav").unlink()
        record = {"file": "studio/music/beat.wav", "sha256": file_hash(path), "bpm": 120, "chapter_from_seconds": 8.0,
                  "title": "Beat", "author": "Tester", "source": "https://example.org/beat", "license": "CC BY-NC 4.0"}
        write_json(self.root / "studio/music.json", record)
        return record

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    def test_the_projects_music_is_bound_played_and_credited(self):
        record = self.add_music()
        from podcast_automate.music import music_hash, music_record
        with self.assertRaises(AppError) as refused:
            self.render(expected_music_hash="")
        self.assertEqual(refused.exception.code, "inputs_changed", "an approval given before the music came")
        # The hash the Studio shows: of the checked record, as music_record dumps it.
        run = self.render(expected_music_hash=music_hash(music_record(self.root)))
        self.assertEqual(run.status, "completed")
        work = self.root / "runs" / run.run_id
        self.assertEqual(json.loads((work / "inputs.json").read_text())["music"], record)
        report = json.loads((self.root / "episodes/ep_001/audio_latest.json").read_text())
        self.assertEqual(report["music"], record)
        self.assertEqual(read_yaml(self.root / "episodes/ep_001/audio_review.yaml")["music"], record)
        export = (self.root / report["parts"][0]["audio"]).parent
        self.assertEqual([place["kind"] for place in json.loads((export / "timeline.json").read_text())["music"]][0],
                         "opening")
        self.assertIn("Musik: „Beat“ von Tester (https://example.org/beat), Lizenz CC BY-NC 4.0.",
                      (export / "show_notes.md").read_text(encoding="utf-8"))
        # Other music needs a new approval; a file changed under its name is refused before anything is recorded.
        write_json(self.root / "studio/music.json", {**record, "title": "Another"})
        with patch("podcast_automate.episode_audio.run_tts", side_effect=AssertionError("must not render")):
            with self.assertRaises(AppError) as caught:
                run_episode_audio(self.root, episode="ep_001")
            self.assertEqual(caught.exception.code, "audio_approval_required")
            (self.root / "studio/music/beat.wav").write_bytes(b"changed")
            with self.assertRaises(AppError) as caught:
                run_episode_audio(self.root, episode="ep_001", approve_audio=True)
            self.assertEqual(caught.exception.code, "music_changed", "the file no longer has the hash it was named with")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    def test_a_changed_pause_policy_needs_a_fresh_approval(self):
        self.assertEqual(self.render().status, "completed")
        from podcast_automate.speech import AudioChoice
        louder = AudioChoice(voices=self.fixture.config.voice_profile,
                             pauses={"same_speaker_ms": 900, "speaker_change_ms": 900, "chapter_break_ms": 1800})
        with patch("podcast_automate.episode_audio.run_tts", side_effect=AssertionError("must not render")):
            with self.assertRaises(AppError) as caught:
                run_episode_audio(self.root, episode="ep_001", audio_choice=louder.model_dump())
        self.assertEqual(caught.exception.code, "audio_approval_required")

    def test_wrong_voice_is_rejected_before_assembly(self):
        def wrong_voice(config, script, root, work, **kwargs):
            paths = self.synthesize(config, script, root, work, **kwargs)
            report = json.loads((work / "tts_report.json").read_text())
            report["segments"][0]["settings"]["voice"] = "wrong"
            write_json(work / "tts_report.json", report)
            return paths
        with patch("podcast_automate.episode_audio.run_tts", side_effect=wrong_voice), \
             patch("podcast_automate.episode_audio.assemble", side_effect=AssertionError("must not assemble")):
            result = run_episode_audio(self.root, episode="ep_001", approve_audio=True)
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.stages["synthesis"].error.code, "invalid_audio")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    def test_a_published_episode_records_against_its_own_research_after_a_new_one_began(self):
        """2026-11-14, the user's decision: a recording binds the research run its script run read, completed and
        intact, not the project's newest one. Until then new focus questions or a new research run refused every
        recording of the published episodes for good („Skript und geprüfte Recherche passen nicht zusammen“)."""
        own = json.loads((self.root / "research/latest.json").read_text(encoding="utf-8"))["run_id"]
        config = read_yaml(self.root / "project.yaml")
        write_yaml(self.root / "project.yaml",
                   {**config, "focus_questions": [*(config.get("focus_questions") or []), "Was kommt danach?"]})
        newer = "run_29991231_000000_000000_newer000"
        write_json(self.root / "research/latest.json", {"run_id": newer})
        write_json(self.root / "research/active.json", {"run_id": newer})
        self.assertEqual(self.render().status, "completed")
        # Its own research must still be as it finished: a changed file of it refuses the recording.
        manifest = read_yaml(manifest_path(self.root, own))
        relative = next(iter(next(stage for stage in manifest["stages"].values() if stage.get("outputs"))["outputs"]))
        with (self.root / relative).open("ab") as stream:
            stream.write(b"\n")
        with patch("podcast_automate.episode_audio.run_tts", side_effect=AssertionError("must not render")):
            with self.assertRaises(AppError) as caught:
                run_episode_audio(self.root, episode="ep_001", approve_audio=True)
        self.assertEqual(caught.exception.code, "invalid_script")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    def test_a_raised_limit_or_time_limit_keeps_a_recording_resumable_while_content_does_not(self):
        """Operational fields never bind a resumed run (D-038), the audio run's too since 2026-11-14: a money limit or a
        longer time limit saved while a recording rests keeps it resumable. A content field still refuses, and so does
        a Qwen setting that decides the sound (model, revision, device, attention, seed)."""
        run = self.render()
        self.assertEqual(run.status, "completed")
        config = read_yaml(self.root / "project.yaml")
        raised = {**config, "research_limits": {**config["research_limits"], "cost_usd": 12.5},
                  "runtime": {**config["runtime"], "tts_timeout_seconds": 7200}}
        write_yaml(self.root / "project.yaml", raised)
        with patch("podcast_automate.episode_audio.run_tts", side_effect=AssertionError("nothing to render")):
            self.assertEqual(run_episode_audio(self.root, resume=True, run_id=run.run_id).status, "completed")
            for name, changed in (("revision", {**raised, "runtime": {**raised["runtime"], "tts_revision": "other"}}),
                                  ("content", {**raised, "audience_level": "Fachleute"})):
                write_yaml(self.root / "project.yaml", changed)
                with self.subTest(name), self.assertRaises(AppError) as caught:
                    run_episode_audio(self.root, resume=True, run_id=run.run_id)
                self.assertEqual(caught.exception.code, "inputs_changed")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    def test_an_engine_file_binds_its_text_whatever_its_line_ends_and_old_byte_hashes_still_resume(self):
        """The engine files are CRLF in a Windows checkout and LF in the wheel and a fresh clone, so a recording bound
        the bytes of one machine. Since 2026-11-14 a recording binds the text with LF line ends; a run that bound the
        CRLF bytes resumes on this checkout and on one with LF line ends."""
        import hashlib
        from podcast_automate import episode_audio
        text = Path(episode_audio.__file__).with_name("qwen_worker.py").read_bytes().replace(b"\r\n", b"\n")
        engine = self.root.parent / "engine" / "qwen_worker.py"
        engine.parent.mkdir()
        engine.write_bytes(text.replace(b"\n", b"\r\n"))
        with patch("podcast_automate.episode_audio.worker_path", return_value=engine):
            run = self.render()
            self.assertEqual(run.status, "completed")
            work = manifest_path(self.root, run.run_id).parent
            inputs = json.loads((work / "inputs.json").read_text(encoding="utf-8"))
            self.assertEqual(inputs["worker_sha256"], hashlib.sha256(text).hexdigest())
            legacy = {**inputs, "worker_sha256": hashlib.sha256(text.replace(b"\n", b"\r\n")).hexdigest()}
            write_yaml(work / "run_manifest.yaml", {**read_yaml(work / "run_manifest.yaml"), "input_hash": digest(legacy)})
            with patch("podcast_automate.episode_audio.run_tts", side_effect=AssertionError("nothing to render")):
                for form in (text.replace(b"\n", b"\r\n"), text):
                    engine.write_bytes(form)
                    self.assertEqual(run_episode_audio(self.root, resume=True, run_id=run.run_id).status, "completed")
            engine.write_bytes(text + b"# changed\n")
            with self.assertRaises(AppError) as caught:
                run_episode_audio(self.root, resume=True, run_id=run.run_id)
            self.assertEqual(caught.exception.code, "inputs_changed")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    def test_markup_characters_in_a_spoken_form_reach_the_engine_as_words(self):
        """2026-11-14: Gemini and ElevenLabs take <…> for a tag and |…| for a listener reaction, so ElevenLabs dropped
        „5 % und über“ of „<5 % und über >95 %“. The engine hears words instead; the operator's own form stays as
        written."""
        form = "Bei <5 % der Fälle zählt |x| nicht."
        write_yaml(self.root / "episodes/ep_001/audio_review.yaml", {"spoken_overrides": {"seg_002": form}})
        self.assertEqual(self.render().status, "completed")
        self.assertIn("Bei weniger als 5 % der Fälle zählt x nicht.", self.spoken)
        report = json.loads((self.root / "episodes/ep_001/audio_latest.json").read_text(encoding="utf-8"))
        self.assertEqual(report["spoken_overrides"], {"seg_002": form})

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    def test_a_recording_without_the_ai_marking_is_named_unmarked(self):
        """D-154's tags stand in every MP3 made since 2026-10-07; an earlier one, or one whose tags did not come back
        from the file, is named unmarked, so the Studio can call it outdated and assemble it again from the cache."""
        from podcast_automate.episode_audio import recording_unmarked
        self.assertEqual(self.render().status, "completed")
        report = json.loads((self.root / "episodes/ep_001/audio_latest.json").read_text(encoding="utf-8"))
        self.assertFalse(recording_unmarked(self.root, report))
        path = (self.root / report["parts"][0]["audio"]).with_name("audio_report.json")
        data = json.loads(path.read_text(encoding="utf-8"))
        for legacy in ({k: v for k, v in data.items() if k not in {"ai_marking", "ai_marking_embedded"}},
                       {**data, "ai_marking_embedded": False}):
            write_json(path, legacy)
            self.assertTrue(recording_unmarked(self.root, report))


class SpokenSymbolsTests(unittest.TestCase):
    def test_markup_characters_are_spoken_as_words_and_the_allowed_tags_stay(self):
        from podcast_automate.episode_audio import spoken_symbols
        self.assertEqual(spoken_symbols("Bei <5 % der Fälle, >95 % nie.", "de-DE"),
                         "Bei weniger als 5 % der Fälle, mehr als 95 % nie.")
        self.assertEqual(spoken_symbols("p <= 0.05 and x >= 3, so A -> B.", "en-US"),
                         "p at most 0.05 and x at least 3, so A → B.")
        self.assertEqual(spoken_symbols("Der Betrag |x| zählt.", "de-DE"), "Der Betrag x zählt.")
        self.assertEqual(spoken_symbols("<sigh> Gut so, <5 %.", "de-DE"), "<sigh> Gut so, weniger als 5 %.")
        plain = "Nichts  zu   ändern."
        self.assertIs(spoken_symbols(plain, "de-DE"), plain)


class MontageOnlyTests(unittest.TestCase):
    def test_a_remix_that_also_switches_expression_is_a_new_recording(self):
        # Codex review on #30: with the expression switch left out of the comparison, a recording made without
        # expression and remixed for new music with expression switched on reused its empty tags, so the episode stayed
        # without expression although the choice now asked for it; switched off, the old tags were spoken again.
        from podcast_automate.episode_audio import montage_only
        voices = {"host_a": "Erinome", "host_b": "Sadachbia"}
        plain = AudioChoice(provider="google_gemini_tts", voices=voices)
        tagged = plain.model_copy(update={"expression": True})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for before, after, remix in ((plain, plain, True), (tagged, tagged, True),
                                         (plain, tagged, False), (tagged, plain, False)):
                report = {"voices": voices, "audio_generation": before.model_dump(), "music": None, "parts": []}
                self.assertIs(montage_only(root, report, after, voices, "theme", "de-DE"), remix,
                              (before.expression, after.expression))


class ListeningSheetTests(unittest.TestCase):
    def test_an_episode_in_parts_names_the_part_of_every_row(self):
        """2026-10-02: each part's times start at 0:00, so a two-part sheet listed "0:00" twice without saying where."""
        from podcast_automate.episode_audio import render_listening_sheet
        script = fixtures.example_script()
        chapters = [{"part": 1, "timestamp": "0:00", "title": "Erstes"}, {"part": 1, "timestamp": "12:30", "title": "Zweites"},
                    {"part": 2, "timestamp": "0:00", "title": "Drittes"}]
        sheet = render_listening_sheet(script, chapters, language="de-DE")
        self.assertIn("| Teil | Zeit | Kapitel | Unklar | Aufmerksamkeit verloren | Aussprache |", sheet)
        self.assertIn("| 1 | 0:00 | Erstes | | | |", sheet)
        self.assertIn("| 2 | 0:00 | Drittes | | | |", sheet)
        # A single part keeps the sheet as it was.
        single = render_listening_sheet(script, chapters[:2], language="de-DE")
        self.assertIn("| Zeit | Kapitel | Unklar | Aufmerksamkeit verloren | Aussprache |", single)
        self.assertIn("| 12:30 | Zweites | | | |", single)
        self.assertNotIn("Teil", single)


class ProjectHashTests(unittest.TestCase):
    def test_a_brief_without_host_names_hashes_as_it_did_before_the_field_existed(self):
        config = TopicBrief(topic="Hash stability")
        dump = config.model_dump(mode="json")
        self.assertIsNone(dump["host_names"])  # the field serialises as null in project.yaml
        self.assertEqual(project_hash(config), digest({k: v for k, v in dump.items() if k != "host_names"}))
        self.assertNotEqual(project_hash(config), digest(dump))
        named = config.model_copy(update={"host_names": {"host_a": "Mara", "host_b": "Jonas"}})
        self.assertNotEqual(project_hash(named), project_hash(config))
        self.assertEqual(project_hash(named), digest(named.model_dump(mode="json")))

    def test_series_goal_and_recency_leave_every_dump_unchanged_while_unset(self):
        """Added 2026-09-30; a brief without them hashes and dumps exactly as before, also in the Python-mode dump
        that teaching supplements bind to."""
        config = TopicBrief(topic="Hash stability")
        for mode in ("json", "python"):
            self.assertFalse({"series_goal", "recency_months"} & set(config.model_dump(mode=mode)), mode)
        legacy = {k: v for k, v in config.model_dump(mode="json").items() if k != "host_names"}
        self.assertEqual(project_hash(config), digest(legacy))
        aimed = config.model_copy(update={"series_goal": {"understand": 3, "evaluate": 1, "apply": 0},
                                          "recency_months": 6})
        self.assertEqual((aimed.model_dump(mode="json")["series_goal"]["understand"],
                          aimed.model_dump(mode="json")["recency_months"]), (3, 6))
        self.assertNotEqual(project_hash(aimed), project_hash(config))
        # Stored as written and read back unchanged; a goal needs at least one aim above zero.
        self.assertEqual(TopicBrief.model_validate(aimed.model_dump(mode="json")), aimed)
        for wrong in ({"series_goal": {"understand": 0, "evaluate": 0, "apply": 0}},
                      {"series_goal": {"understand": 4, "evaluate": 0, "apply": 0}}, {"recency_months": 0}):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                TopicBrief.model_validate({**config.model_dump(mode="json"), **wrong})

    def test_a_recorded_run_still_matches_its_unchanged_project(self):
        from podcast_automate.models import RunManifest, StageRecord
        from podcast_automate.storage import init_project
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "project"
            config = TopicBrief(topic="Recorded before host names existed")
            init_project(root, config)
            recorded = digest({k: v for k, v in config.model_dump(mode="json").items() if k != "host_names"})
            manifest = RunManifest(run_id="run_old", kind="audio_probe", project_hash=recorded, input_hash="x",
                                   stages={"synthesis": StageRecord()})
            write_yaml(manifest_path(root, "run_old"), manifest.model_dump(mode="json"))
            self.assertFalse(status(root, "run_old")["project_changed"])


if __name__ == "__main__":
    unittest.main()
