import json
import math
import re
import shutil
import struct
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from podcast_automate.audio import assemble, audio_info, chapter_metadata, embedded_chapters, ffmpeg, metadata_value, run_tts
from podcast_automate.errors import AppError
from podcast_automate.models import TopicBrief
from podcast_automate.speech import PausePolicy
from podcast_automate.runner import probe_script, run_probe
from podcast_automate.storage import file_hash, init_project, write_json


def tone(path: Path, *, silent=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    rate = 22050
    samples = [0 if silent else int(4000 * math.sin(2 * math.pi * 230 * i / rate))
               for i in range(rate)]
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        stream.writeframes(struct.pack(f"<{len(samples)}h", *samples))


def take_with_gap(path: Path, gap: float, *, amplitude=4000, clicks=0, tail=0.5):
    """Half a second of tone, ``gap`` seconds of silence, ``tail`` seconds of tone; ``clicks`` is the height of spikes
    eight times a second, the kind of peak that pushed loudnorm out of its linear mode."""
    path.parent.mkdir(parents=True, exist_ok=True)
    rate = 22050
    sound = [int(amplitude * math.sin(2 * math.pi * 230 * i / rate)) for i in range(rate // 2)]
    if clicks:
        for i in range(0, len(sound), rate // 8):
            sound[i] = clicks
    samples = sound + [0] * round(gap * rate) + sound[:round(tail * rate)]
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        stream.writeframes(struct.pack(f"<{len(samples)}h", *samples))


class SilenceTests(unittest.TestCase):
    def test_silent_runs_include_the_edges_and_only_long_runs_are_shortened(self):
        from array import array
        from podcast_automate.audio import shortened_silences, silent_runs
        rate, loud = 1000, [1000] * 100
        samples = array("h", [0] * 300 + loud + [0] * 2000 + loud + [0] * 1000)
        self.assertEqual(silent_runs(samples, rate), [(0, 300), (400, 2000), (2500, 1000)])
        shortened, removed = shortened_silences(samples, rate)
        # Only the 2 s run exceeds 1.5 s; it keeps 0.6 s at each end, so speech neither starts nor stops abruptly.
        self.assertEqual(removed, 800)
        self.assertEqual(silent_runs(shortened, rate), [(0, 300), (400, 1200), (1700, 1000)])
        # Interleaved stereo is measured per frame.
        stereo = array("h", [value for sample in samples for value in (sample, sample)])
        self.assertEqual(silent_runs(stereo, rate, channels=2), silent_runs(samples, rate))
        untouched = array("h", loud + [0] * 1500 + loud)
        self.assertEqual(shortened_silences(untouched, rate), (untouched, 0))

    def test_only_a_short_sound_after_a_silence_at_the_very_end_is_a_stray_one(self):
        """2026-12-29: 1:32 into „Das Gedächtnis der Firma“ 1 an ElevenLabs take ended on 40 ms of the next passage."""
        from array import array
        from podcast_automate.audio import clean_end
        rate = 1000

        def take(silence, sound, rest=0):
            return array("h", [1000] * 700 + [0] * silence + [1000] * sound + [0] * rest)
        for silence, sound in ((460, 40), (200, 20), (300, 240), (900, 60)):
            with self.subTest(silence=silence, sound=sound):
                # The cut lies 40 ms before the sound, so nothing of its onset is left.
                self.assertEqual(clean_end(take(silence, sound), rate), (take(silence - 40, 0), sound + 40))
        # Interleaved stereo loses whole frames.
        stereo = array("h", [value for sample in take(460, 40) for value in (sample, sample)])
        self.assertEqual(clean_end(stereo, rate, channels=2)[1], 80)
        self.assertEqual(len(clean_end(stereo, rate, channels=2)[0]), len(stereo) - 160)
        # A closing word („Oder?“ took 340 ms), the release of a final t behind its closure (60 ms at most in 2,855
        # takes), a last syllable and a take whose only sound is short all stay, whole in length; as they end in the
        # middle of a sound, they fade out over 20 ms.
        for name, kept in (("word", take(460, 340)), ("release", take(60, 40)), ("syllable", take(180, 120)),
                           ("only", array("h", [0] * 300 + [1000] * 60)), ("only, later", array("h", [0] * 100 + [1000] * 60))):
            with self.subTest(name=name):
                result, removed = clean_end(kept, rate)
                self.assertEqual((len(result), removed), (len(kept), 0))
                self.assertEqual(result[:-20], kept[:-20])
                self.assertEqual(result[-1], 0)
                self.assertEqual(list(result[-20:]), sorted(result[-20:], reverse=True))
        # What ends in silence, a short sound before it included, stays as recorded.
        for quiet in (take(460, 0), take(460, 40, rest=60), array("h", [0] * 400), array("h")):
            self.assertEqual(clean_end(quiet, rate), (quiet, 0))

    def test_a_very_short_sound_close_behind_the_last_word_is_a_stray_one_too(self):
        """2026-12-30: 19:15 into „Das Gedächtnis der Firma“ 4 a take ended 180 ms after „… war schlecht.“ on 40 ms of
        the next voice's first word, just under the silence the first rule waits for; in episode 5 it was 70 ms."""
        from array import array
        from podcast_automate.audio import clean_end
        rate = 1000

        def take(silence, sound, rest=0):
            return array("h", [8000] * 700 + [0] * silence + [5000] * sound + [0] * rest)
        for silence, sound, kept in ((195, 35, 155), (180, 40, 140), (180, 70, 140), (80, 60, 40), (70, 10, 35)):
            with self.subTest(silence=silence, sound=sound):
                result, removed = clean_end(take(silence, sound), rate)
                # The windows of 10 ms are counted from the end, so an edge may lie up to 5 ms off.
                self.assertEqual(len(result) + removed, 700 + silence + sound)
                self.assertAlmostEqual(len(result), 700 + kept, delta=5)
                self.assertEqual(result, take(len(result) - 700, 0))
        stereo = array("h", [value for sample in take(180, 40) for value in (sample, sample)])
        self.assertEqual(clean_end(stereo, rate, channels=2)[1], 80)
        # One that comes to its end before the file does stays as recorded.
        whole = take(180, 40, rest=60)
        self.assertEqual(clean_end(whole, rate), (whole, 0))

    def test_a_breath_that_breaks_off_after_the_last_word_goes_with_the_sound_behind_it(self):
        """2026-12-29: 12:07 into „Vom Transformer bis heute“ 1 a take went on after „Aber so was von!“ with 60 ms of
        silence, 110 ms of the next voice breathing in and 40 ms of its first sound."""
        from array import array
        from podcast_automate.audio import clean_end
        rate = 1000

        def take(silence, breath, sound, rest=0):
            return array("h", [8000] * 700 + [0] * silence + [400] * breath + [2000] * sound + [0] * rest)
        for silence, breath, sound, kept in ((60, 110, 40, 30), (400, 300, 20, 360), (240, 90, 190, 200),
                                             (130, 250, 0, 90)):
            with self.subTest(silence=silence, breath=breath, sound=sound):
                # Nothing of the breath is left, and the last word keeps its fading end.
                self.assertEqual(clean_end(take(silence, breath, sound), rate),
                                 (take(kept, 0, 0), silence - kept + breath + sound))
        stereo = array("h", [value for sample in take(60, 110, 40) for value in (sample, sample)])
        self.assertEqual(clean_end(stereo, rate, channels=2)[1], 180)
        # A soft final consonant behind its closure, a last syllable that starts softly and a breath with no silence
        # before it stay whole in length; a breath that came to its end stays as recorded.
        for name, kept in (("consonant", take(60, 80, 0)), ("syllable", take(60, 80, 300)), ("no silence", take(0, 300, 20))):
            with self.subTest(name=name):
                result, removed = clean_end(kept, rate)
                self.assertEqual((len(result), removed, result[:-20]), (len(kept), 0, kept[:-20]))
        whole = take(60, 300, 0, rest=60)
        self.assertEqual(clean_end(whole, rate), (whole, 0))


class TtsLanguageTests(unittest.TestCase):
    def test_project_language_reaches_worker_request(self):
        for locale, language in (("de-DE", "German"), ("en-US", "English")):
            with self.subTest(locale=locale), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                config = TopicBrief(topic="Voice comparison", language=locale)
                script = probe_script(locale)

                def worker(command, *, timeout):
                    request = json.loads((root / "tts_request.json").read_text(encoding="utf-8"))
                    self.assertEqual(request["language"], language)
                    self.assertEqual(request["voices"], config.voice_profile)
                    rows = []
                    for segment in request["segments"]:
                        path = root / "cache/audio" / f"{segment['segment_id']}.wav"
                        tone(path)
                        rows.append({"segment_id": segment["segment_id"], "path": str(path),
                                     "sha256": file_hash(path)})
                    write_json(root / "tts_report.json", {"segments": rows})
                    return subprocess.CompletedProcess(command, 0)

                with patch("podcast_automate.audio.run_process", side_effect=worker):
                    self.assertEqual(len(run_tts(config, script, root, root)), 4)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
class AudioTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "Audio mit Leerzeichen & ä"
        self.root.mkdir()
        self.script = probe_script()
        self.paths = []
        for index in range(len(self.script.segments)):
            path = self.root / f"source {index}.wav"
            tone(path)
            self.paths.append(path)

    def music(self, seconds=24.0):
        """A piece at 120 BPM with a short tone on every beat, so the montage's places can be heard back."""
        path = self.root / "music.wav"
        rate = 22050
        samples = [int(6000 * math.sin(2 * math.pi * 440 * i / rate)) if i % (rate // 2) < rate // 20 else 0
                   for i in range(round(seconds * rate))]
        with wave.open(str(path), "wb") as stream:
            stream.setparams((1, 2, rate, 0, "NONE", "not compressed"))
            stream.writeframes(struct.pack(f"<{len(samples)}h", *samples))
        return {"path": path, "bar_seconds": 2.0, "chapter_from": 8.0,
                "credit": {"title": "Beat", "author": "Tester", "source": "https://example.org/beat", "license": "CC0"}}

    def level(self, path, start, seconds):
        log = ffmpeg(["-ss", str(start), "-t", str(seconds), "-i", str(path), "-af", "volumedetect", "-f", "null", "-"])
        return float(re.search(r"mean_volume: ([-\d.]+)", log)[1])

    def test_music_plays_before_the_first_word_between_the_chapters_and_after_the_last(self):
        """D-189, the user's samples of 2026-11-08: four bars before the first word, two bars between the chapters with
        the new chapter's first word on the bar after them, and the ending played on after the last word. The chapter
        marks begin with their music; the first at 0:00."""
        plain, output = self.root / "plain", self.root / "music"
        assemble(self.script, self.paths, plain)
        assemble(self.script, self.paths, output, music=self.music())
        timeline = json.loads((output / "timeline.json").read_text())
        opening, chapter, ending = timeline["music"]
        self.assertEqual([place["kind"] for place in timeline["music"]], ["opening", "chapter", "ending"])
        segments = timeline["segments"]
        self.assertAlmostEqual(segments[0]["start_seconds"], 8.0, places=3)
        following = next(row for row in segments if row["chapter_id"] == chapter["chapter_id"])
        self.assertAlmostEqual(following["start_seconds"], chapter["speech_seconds"], places=3)
        self.assertAlmostEqual(chapter["speech_seconds"] - chapter["start_seconds"], 4.0, places=3)
        self.assertAlmostEqual(ending["start_seconds"], segments[-1]["speech_end_seconds"] - 6.0, places=3)
        self.assertAlmostEqual(timeline["pcm_duration_seconds"], segments[-1]["speech_end_seconds"] + 12.0, places=2)
        chapters = json.loads((output / "chapters.json").read_text())["chapters"]
        self.assertEqual(chapters[0]["start_seconds"], 0.0)
        self.assertAlmostEqual(chapters[1]["start_seconds"], chapter["start_seconds"])
        self.assertEqual(chapters[0]["end_seconds"], chapters[1]["start_seconds"])
        self.assertAlmostEqual(chapters[1]["end_seconds"], timeline["pcm_duration_seconds"])
        # Heard back: where the plain montage has its first word, the opening plays alone, and after the last word
        # the ending goes on where the plain one is over.
        mp3 = output / "audio.mp3"
        self.assertGreater(self.level(mp3, 1.0, 5.0), -45)
        self.assertGreater(self.level(mp3, segments[-1]["speech_end_seconds"] + 2.0, 4.0), -45)
        report = json.loads((output / "audio_report.json").read_text())
        self.assertEqual({key: report["music"][key] for key in ("title", "author", "license", "places")},
                         {"title": "Beat", "author": "Tester", "license": "CC0", "places": 3})
        measured = ffmpeg(["-i", str(mp3), "-af", "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json", "-f", "null", "-"])
        levels = json.loads(re.findall(r'\{\s*"input_i".*?\}', measured, flags=re.DOTALL)[-1])
        self.assertAlmostEqual(float(levels["input_i"]), -16, delta=0.6)
        self.assertNotIn("music", json.loads((plain / "timeline.json").read_text()), "no music, no music places")

    def test_montage_reports_each_step_to_its_caller(self):
        steps = []
        assemble(self.script, self.paths, self.root / "reported",
                 progress=lambda step, done=0, total=0: steps.append((step, done, total)))
        count = len(self.paths)
        self.assertEqual(steps[:count], [("normalize", index, count) for index in range(count)])
        self.assertEqual([row[0] for row in steps[count:]], ["loudness", "encode"])

    def test_the_montage_works_in_its_scratch_folder_and_clears_what_a_hard_stop_left(self):
        """2026-11-14: the montage's temporary files lay in the export folder, and a Studio stop (taskkill /F) left up to
        1.7 GB of WAVs there for good. They go into the caller's scratch folder (the run's own), and every montage first
        removes the mix-* folders an earlier one left, there and in the export folder."""
        scratch, output = self.root / "work", self.root / "export"
        for left in (scratch / "mix-stopped", output / "mix-older"):
            left.mkdir(parents=True)
            (left / "mixed.wav").write_bytes(b"left over")
        used, original = [], tempfile.TemporaryDirectory

        def spy(*args, **kwargs):
            used.append(Path(kwargs["dir"]))
            return original(*args, **kwargs)
        with patch("podcast_automate.audio.tempfile.TemporaryDirectory", side_effect=spy):
            assemble(self.script, self.paths, output, scratch=scratch)
        self.assertEqual(used, [scratch])
        self.assertEqual((list(scratch.glob("mix-*")), list(output.glob("mix-*"))), ([], []))
        self.assertTrue((output / "audio.mp3").is_file())

    def test_montage_real_mp3_and_measured_chapters(self):
        output = self.root / "result"
        produced = assemble(self.script, self.paths, output)
        self.assertEqual(len(produced), 5)
        info = audio_info(output / "audio.mp3")
        audio_stream = next(s for s in info["streams"] if s["codec_type"] == "audio")
        self.assertEqual(audio_stream["codec_name"], "mp3")
        self.assertEqual(audio_stream["channels"], 2)
        self.assertEqual(int(audio_stream["sample_rate"]), 44100)
        measured = ffmpeg(["-i", str(output / "audio.mp3"), "-af",
                           "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json", "-f", "null", "-"])
        levels = json.loads(re.findall(r'\{\s*"input_i".*?\}', measured, flags=re.DOTALL)[-1])
        self.assertAlmostEqual(float(levels["input_i"]), -16, delta=0.6)
        expected = 4 + sum(s.pause_after_ms for s in self.script.segments) / 1000
        self.assertAlmostEqual(float(info["format"]["duration"]), expected, delta=0.1)
        timeline = json.loads((output / "timeline.json").read_text())
        self.assertAlmostEqual(timeline["segments"][1]["start_seconds"], 1.45)
        chapters = json.loads((output / "chapters.json").read_text())["chapters"]
        self.assertAlmostEqual(chapters[1]["start_seconds"], 3.25)
        self.assertIn(self.script.segments[0].text, (output / "transcript.md").read_text(encoding="utf-8"))

    def test_pause_minimums_apply_per_transition_and_a_longer_planned_pause_is_kept(self):
        script = self.script.model_copy(deep=True)
        # Four segments: same speaker, speaker change, chapter break, then the end.
        for segment in script.segments[:3]:
            segment.chapter_id = segment.scene_id = "dialog"
        script.segments[0].speaker_id = script.segments[1].speaker_id = "host_a"
        script.segments[2].speaker_id = "host_b"
        for segment in script.segments:
            segment.pause_after_ms = 100
        script.segments[1].pause_after_ms = 2000
        pauses = PausePolicy()
        produced = assemble(script, self.paths, self.root / "paused", pauses=pauses)
        self.assertEqual(len(produced), 5)
        timeline = json.loads((self.root / "paused/timeline.json").read_text())["segments"]
        self.assertEqual([row["pause_reason"] for row in timeline],
                         ["same_speaker", "speaker_change", "chapter_break", "episode_end"])
        self.assertEqual([row["pause_ms"] for row in timeline],
                         [pauses.same_speaker_ms, 2000, pauses.chapter_break_ms, 100])
        for row in timeline[:-1]:
            measured = round((row["end_seconds"] - row["speech_end_seconds"]) * 1000)
            self.assertAlmostEqual(measured, row["pause_ms"], delta=2)
        report = json.loads((self.root / "paused/audio_report.json").read_text())
        self.assertEqual(report["pause_policy"], pauses.model_dump())
        self.assertAlmostEqual(report["applied_pause_seconds"], (250 + 2000 + 900 + 100) / 1000, places=3)
        # The produced MP3, not the timeline's own arithmetic: four one-second tones plus the
        # planned pauses would be 6.3 s; the two raised pauses add 0.15 s and 0.8 s.
        measured = float(audio_info(self.root / "paused/audio.mp3")["format"]["duration"])
        planned = 4 + (100 + 2000 + 100 + 100) / 1000
        raised = ((pauses.same_speaker_ms - 100) + (pauses.chapter_break_ms - 100)) / 1000
        self.assertGreaterEqual(measured + 0.1, planned + raised)
        self.assertAlmostEqual(measured, planned + raised, delta=0.1)

    def test_peaks_are_limited_after_the_linear_gain_and_the_report_names_the_mode(self):
        """2026-10-02: in 29 of 30 exports loudnorm's linear mode fell back to dynamic compression without saying so,
        because the gain would have lifted the true peak above -1.5 dBTP. A quiet take with clicks forces that case."""
        paths = []
        for index in range(len(self.script.segments)):
            paths.append(self.root / f"peaky {index}.wav")
            take_with_gap(paths[-1], 0.5, amplitude=700, clicks=2500)
        assemble(self.script, paths, self.root / "limited")
        report = json.loads((self.root / "limited/audio_report.json").read_text())
        levels = report["input_loudness"]
        self.assertEqual(report["target_lufs"], -16)
        self.assertEqual(report["loudness_mode"], "linear_gain_limiter")
        self.assertAlmostEqual(report["gain_db"], -16 - float(levels["input_i"]), places=2)
        self.assertGreater(float(levels["input_tp"]) + report["gain_db"], -1.5, "the case loudnorm handled dynamically")
        self.assertAlmostEqual(report["output_loudness"]["integrated_lufs"], -16, delta=1)
        self.assertLessEqual(report["output_loudness"]["true_peak_dbtp"], -1.5)
        # Measured again on the produced MP3, not taken from the report.
        measured = ffmpeg(["-i", str(self.root / "limited/audio.mp3"), "-af",
                           "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json", "-f", "null", "-"])
        output = json.loads(re.findall(r'\{\s*"input_i".*?\}', measured, flags=re.DOTALL)[-1])
        self.assertAlmostEqual(float(output["input_i"]), -16, delta=1)
        self.assertLessEqual(float(output["input_tp"]), -1.5)

    def test_dead_air_is_shortened_only_in_segments_with_a_pause_tag(self):
        """A <long pause> left 3.5 to 7.3 s of silence in the 29 Sep exports (2026-10-02)."""
        paths = []
        for index in range(len(self.script.segments)):
            paths.append(self.root / f"gap {index}.wav")
            take_with_gap(paths[-1], 4.0)
        tagged = self.script.segments[1].segment_id
        assemble(self.script, paths, self.root / "trimmed", trim_pauses={tagged})
        timeline = json.loads((self.root / "trimmed/timeline.json").read_text())["segments"]
        # One second of tone around the gap: 4 s untouched, cut to 1.2 s in the tagged segment. The silence is
        # measured in 20 ms windows, so resampler ringing at its edge may cost one window.
        for row, seconds in zip(timeline, [5.0, 2.2, 5.0, 5.0], strict=True):
            self.assertAlmostEqual(row["speech_end_seconds"] - row["start_seconds"], seconds, delta=0.025)
        self.assertEqual([row.get("trimmed_silence_ms") is None for row in timeline], [True, False, True, True])
        self.assertAlmostEqual(timeline[1]["trimmed_silence_ms"], 2800, delta=25)
        report = json.loads((self.root / "trimmed/audio_report.json").read_text())
        self.assertAlmostEqual(report["trimmed_silence_seconds"], 2.8, delta=0.025)
        expected = 17.2 + sum(s.pause_after_ms for s in self.script.segments) / 1000
        self.assertAlmostEqual(float(audio_info(self.root / "trimmed/audio.mp3")["format"]["duration"]), expected, delta=0.1)

    def test_a_stray_sound_at_a_recordings_end_is_cut_only_where_asked(self):
        """The timeline is measured on what is left; the recordings themselves are never changed (2026-12-29)."""
        paths = []
        for index in range(len(self.script.segments)):
            paths.append(self.root / f"stray {index}.wav")
            take_with_gap(paths[-1], 0.5, tail=0.05 if index == 1 else 0.5)
        before = [file_hash(path) for path in paths]
        assemble(self.script, paths, self.root / "as recorded")
        assemble(self.script, paths, self.root / "cleaned", clean_ends=True)
        folders = [self.root / "as recorded", self.root / "cleaned"]
        plain, clean = (json.loads((folder / "timeline.json").read_text())["segments"] for folder in folders)
        for rows, lengths in ((plain, [1.5, 1.05, 1.5, 1.5]), (clean, [1.5, 0.96, 1.5, 1.5])):
            for row, seconds in zip(rows, lengths, strict=True):
                self.assertAlmostEqual(row["speech_end_seconds"] - row["start_seconds"], seconds, delta=0.025)
        self.assertEqual([row.get("stray_end_ms") is None for row in clean], [True, False, True, True])
        self.assertAlmostEqual(clean[1]["stray_end_ms"], 90, delta=25)
        reports = [json.loads((folder / "audio_report.json").read_text()) for folder in folders]
        self.assertEqual([report.get("stray_ends_cut") for report in reports], [None, 1])
        durations = [float(audio_info(folder / "audio.mp3")["format"]["duration"]) for folder in folders]
        self.assertAlmostEqual(durations[0] - durations[1], clean[1]["stray_end_ms"] / 1000, delta=0.03)
        self.assertEqual([file_hash(path) for path in paths], before)

    def test_without_a_policy_the_planned_pauses_are_used_unchanged(self):
        assemble(self.script, self.paths, self.root / "unchanged")
        timeline = json.loads((self.root / "unchanged/timeline.json").read_text())["segments"]
        self.assertEqual([row["pause_ms"] for row in timeline],
                         [s.pause_after_ms for s in self.script.segments])
        self.assertIsNone(json.loads((self.root / "unchanged/audio_report.json").read_text())["pause_policy"])

    def test_chapters_are_written_into_the_mp3_and_read_back(self):
        script = self.script.model_copy(deep=True)
        assemble(script, self.paths, self.root / "chaptered")
        saved = json.loads((self.root / "chaptered/chapters.json").read_text(encoding="utf-8"))
        self.assertEqual([row["title"] for row in saved["chapters"]],
                         [c.title for c in script.chapters])
        written = embedded_chapters(self.root / "chaptered/audio.mp3")
        self.assertEqual([row["title"] for row in written], [c.title for c in script.chapters])
        self.assertAlmostEqual(written[1]["start_seconds"], saved["chapters"][1]["start_seconds"], delta=0.05)
        self.assertTrue(json.loads((self.root / "chaptered/audio_report.json").read_text())["chapters_embedded"])

    def test_chapter_titles_with_metadata_characters_survive_the_round_trip(self):
        # FFmpeg's metadata file reserves '=', ';', '#', the backslash and the newline.
        self.assertEqual(metadata_value("a=b;c#d\\e\nf"), "a\\=b\\;c\\#d\\\\e\\\nf")
        script = self.script.model_copy(deep=True)
        script.title = "Titel = mit; Zeichen #1 \\ Ende"
        script.chapters[0].title = "Teil 1: x=y; #1 \\ Ende"
        script.chapters[1].title = "Zweiter; Teil = #2"
        metadata = chapter_metadata(script.title, [{"title": script.chapters[0].title, "start_seconds": 0, "end_seconds": 1}])
        self.assertIn("title=Titel \\= mit\\; Zeichen \\#1 \\\\ Ende", metadata)
        self.assertIn("title=Teil 1: x\\=y\\; \\#1 \\\\ Ende", metadata)
        assemble(script, self.paths, self.root / "escaped")
        written = embedded_chapters(self.root / "escaped/audio.mp3")
        self.assertEqual([row["title"] for row in written], [c.title for c in script.chapters])
        self.assertTrue(json.loads((self.root / "escaped/audio_report.json").read_text())["chapters_embedded"])
        # The report compares the titles that came back, not only how many chapters there are.
        wrong = [{**row, "title": "anders"} for row in written]
        with patch("podcast_automate.audio.embedded_chapters", return_value=wrong):
            assemble(script, self.paths, self.root / "mismatch")
        self.assertFalse(json.loads((self.root / "mismatch/audio_report.json").read_text())["chapters_embedded"])

    def test_every_mp3_carries_the_ai_marking_in_its_tags(self):
        """D-154 (EU AI Act Art. 50(2), 2026-10-07): the exported MP3 says in machine-readable tags that it was made
        with AI: the IPTC digital source type for media a trained model generated, AI_GENERATED and a comment in the
        podcast's language. Read back from the file with ffprobe, next to the title and the chapters."""
        iptc = "http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia"
        self.assertEqual(self.script.purpose, "technical_probe")
        assemble(self.script, self.paths, self.root / "marked")
        tags = audio_info(self.root / "marked/audio.mp3")["format"]["tags"]
        self.assertEqual((tags["title"], tags["DIGITAL_SOURCE_TYPE"], tags["AI_GENERATED"], tags["comment"]),
                         (self.script.title, iptc, "true", "KI-generiert: Sprache mit synthetischen Stimmen erzeugt."))
        report = json.loads((self.root / "marked/audio_report.json").read_text(encoding="utf-8"))
        self.assertEqual((report["ai_marking_embedded"], report["chapters_embedded"]), (True, True))
        # An English episode: the comment names the script a model wrote, in English.
        episode = self.script.model_copy(update={"purpose": "deep_dive"})
        assemble(episode, self.paths, self.root / "marked_en", language="en-US")
        tags = audio_info(self.root / "marked_en/audio.mp3")["format"]["tags"]
        self.assertEqual((tags["DIGITAL_SOURCE_TYPE"], tags["AI_GENERATED"], tags["comment"]),
                         (iptc, "true", "AI-generated: script written by a language model, speech made with synthetic voices."))
        self.assertIn("First audio version for listening review.",
                      (self.root / "marked_en/transcript.md").read_text(encoding="utf-8"))
        # The report says what the file carries, not what was asked for.
        def untagged(path):
            data = audio_info(path)
            data["format"].pop("tags", None)
            return data
        with patch("podcast_automate.audio.audio_info", side_effect=untagged):
            assemble(self.script, self.paths, self.root / "unmarked")
        self.assertFalse(json.loads((self.root / "unmarked/audio_report.json").read_text())["ai_marking_embedded"])

    def test_the_transcript_names_roles_or_host_names_never_the_voice_preset(self):
        assemble(self.script, self.paths, self.root / "roles")
        transcript = (self.root / "roles/transcript.md").read_text(encoding="utf-8")
        self.assertIn("**Host A:**", transcript)
        self.assertNotIn("**Aiden:**", transcript)
        assemble(self.script, self.paths, self.root / "named", labels={"host_a": "Mara", "host_b": "Jonas"})
        named = (self.root / "named/transcript.md").read_text(encoding="utf-8")
        self.assertIn("**Mara:**", named)
        self.assertIn("**Jonas:**", named)

    def test_missing_silent_and_overlong_audio_are_blocked(self):
        for case in ("missing", "silent", "overlong"):
            with self.subTest(case=case):
                paths = list(self.paths)
                if case == "missing":
                    paths[0] = self.root / "missing.wav"
                elif case == "silent":
                    paths[0] = self.root / "silent.wav"
                    tone(paths[0], silent=True)
                output = self.root / case
                with self.assertRaises(AppError):
                    assemble(self.script, paths, output, max_seconds=1 if case == "overlong" else 1800)
                self.assertFalse((output / "audio.mp3").exists())

    def test_resume_after_montage_failure_reuses_synthesis(self):
        project = self.root / "project"
        init_project(project, TopicBrief(topic="Voice sample", language="en-US"))

        def synthesize(config, script, root, work, **kwargs):
            self.assertEqual(config.language, "en-US")
            self.assertEqual(script.title, "Podcast Automate – Technical Voice Sample")
            rows, paths = [], []
            for index, segment in enumerate(script.segments):
                path = root / "cache/audio" / f"cached_{index}.wav"
                tone(path)
                paths.append(path)
                rows.append({"segment_id": segment.segment_id, "path": str(path),
                             "sha256": file_hash(path)})
            write_json(work / "tts_report.json", {"segments": rows})
            return paths

        with patch("podcast_automate.runner.run_tts", side_effect=synthesize) as synth:
            with patch("podcast_automate.runner.assemble",
                       side_effect=AppError("Unterbrochen", code="test_failure")):
                first = run_probe(project, kind="audio_probe", approve_audio=True)
            self.assertEqual(first.status, "failed")
            self.assertEqual(first.stages["synthesis"].status, "completed")
            second = run_probe(project, resume=True)
            third = run_probe(project, resume=True)
        self.assertEqual(second.status, "completed")
        self.assertEqual(third.run_id, first.run_id)
        self.assertEqual(synth.call_count, 1)
        self.assertEqual(third.stages["assembly"].attempts, 2)
        transcript = (project / "probes/audio" / third.run_id / "transcript.md").read_text(encoding="utf-8")
        self.assertIn("Technical voice sample; not a researched podcast episode.", transcript)
        self.assertIn(probe_script("en-US").segments[0].text, transcript)


if __name__ == "__main__":
    unittest.main()
