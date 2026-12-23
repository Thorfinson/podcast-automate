"""What the three API speech routes share about one take (speech_takes): asking once more, the check of single turns,
the segments an error names and what was billed. No request leaves a test: each engine's opener is patched."""
import base64
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError

from podcast_automate import elevenlabs_speech, google_speech, speech
from podcast_automate.errors import AppError
from podcast_automate.models import EpisodeScript
from podcast_automate.speech import AudioChoice, take_defect
from podcast_automate.speech_takes import (SpeechUsage, in_passage, rate_defect, recording_view, run_usage, turn_defect,
                                           usage_sum)
from podcast_automate.storage import write_json
from tests import script_fixtures as fixtures
from tests.test_elevenlabs_speech import KEY, VOICES
from tests.test_google_speech import answer, pcm, segments, text_answer, wav_bytes
from tests.test_speech import response, take

WORDS = "Diese Erklärung ist lang genug, damit die Geschwindigkeit geprüft wird. "


def eleven_answer(seconds, credits="416", audio=True):
    """ElevenLabs' answer for turns of ``seconds`` each, with the time of every turn as the service returns it."""
    rows, start = [], 0.0
    for index, length in enumerate(seconds):
        rows.append({"voice_id": VOICES["host_b" if index % 2 == 0 else "host_a"], "dialogue_input_index": index,
                     "start_time_seconds": start, "end_time_seconds": start + length})
        start += length
    body = io.BytesIO(json.dumps({"voice_segments": rows, **({"audio_base64": base64.b64encode(pcm(start)).decode()}
                                                             if audio else {"error": {"message": "Not spoken"}})
                                  }).encode())
    body.status, body.headers = 200, {"character-cost": credits, "request-id": "req-1"}
    return body


def cut(reply):
    """``reply`` with a declared length longer than what arrives, as a transfer cut on the way."""
    reply.headers["Content-Length"] = str(len(reply.getvalue()) + 10)
    return reply


class RateTests(unittest.TestCase):
    def test_a_turn_that_lists_numbers_is_not_too_slow(self):
        """2026-12-23: the only two of 10,534 real turns under 8 characters per second list years and three-digit
        numbers. Written they are 101 characters in 17.4 s, spoken about 220, which is normal speech."""
        years = "Die Jahre waren 1974, 1983, 1997, 2011 und 2024, und in jedem davon geschah dasselbe noch einmal so, ja."
        self.assertEqual(rate_defect(years, 17.4), "")
        self.assertEqual(take_defect(take(17.4), years), "")
        self.assertIn("Zeichen pro Sekunde", rate_defect("x" * len(years), 17.4), "the same length without a digit")
        # A list of numbers cut to a tenth is still too fast, and one of a minute still too slow.
        self.assertIn("Zeichen pro Sekunde", rate_defect(years, 2))
        self.assertIn("Zeichen pro Sekunde", rate_defect(years, 60))

    def test_one_cut_or_doubled_turn_is_found_in_a_passage_that_is_plausible_as_a_whole(self):
        text = WORDS * 3
        turns = [("host_b", "[curious] " + text), ("host_a", text), ("host_b", "Ja."), ("host_a", text)]
        normal = len(text) / 16

        def rows(seconds):
            return [{"dialogue_input_index": index, "start_time_seconds": 10 * index, "end_time_seconds": 10 * index + length}
                    for index, length in enumerate(seconds)]
        self.assertEqual(turn_defect(rows([normal, normal, 2, normal]), turns), "")
        short = [normal, 3, 0.3, normal]
        self.assertEqual(rate_defect(" ".join(t for _, t in turns), sum(short)), "", "the passage as a whole passes")
        self.assertIn("Redebeitrag 2 von 4", turn_defect(rows(short), turns))
        self.assertIn("Redebeitrag 4 von 4", turn_defect(rows([normal, normal, 0.3, normal * 2.2]), turns))
        self.assertIn("Redebeitrag 4 von 4 fehlt", turn_defect(rows([normal, normal, 0.3]), turns))
        # Without times (an older record, a fake) nothing is claimed.
        self.assertEqual(turn_defect([{"dialogue_input_index": 0}], turns), "")
        self.assertEqual(turn_defect([], turns), "")


class EngineCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.script = segments(("c1", "c1", "host_b", 60), ("c1", "c1", "host_a", 120))
        self.spoken = {s.segment_id: s.text for s in self.script}
        gemini = {"host_a": "Erinome", "host_b": "Sadachbia"}
        self.routes = {
            "openrouter": (speech, speech.GeminiSpeech(KEY), lambda engine: engine.synthesize(
                "Hallo zusammen.", "Aoede", "de-DE", self.root / "o"), lambda: response(), lambda: response(b"")),
            "google": (google_speech, google_speech.GoogleSpeech(KEY), lambda engine: engine.synthesize(
                self.script, self.spoken, gemini, "de-DE", self.root / "g"),
                lambda: answer(wav_bytes(pcm(12))), lambda: text_answer("I cannot say this.")),
            "elevenlabs": (elevenlabs_speech, elevenlabs_speech.ElevenLabsSpeech(KEY), lambda engine: engine.synthesize(
                self.script, self.spoken, VOICES, "de-DE", self.root / "e"),
                lambda: eleven_answer([4, 8]), lambda: eleven_answer([4, 8], audio=False))}


class AskAgainTests(EngineCase):
    def test_an_answer_cut_before_its_declared_length_is_asked_again(self):
        """2026-12-23: http.client returns the short data without an error, so on Google and ElevenLabs a cut transfer
        stopped the episode as an unreadable answer instead of the two promised retries."""
        for name, (module, engine, call, good, _) in self.routes.items():
            with self.subTest(name), patch.object(module, "build_opener") as build, patch.object(module.time, "sleep"):
                build.return_value.open.side_effect = [cut(good()), good()]
                self.assertTrue(call(engine).is_file())
                self.assertEqual(build.return_value.open.call_count, 2)
                self.assertEqual([row["accepted"] for row in engine.usage.rows], [False, True],
                                 "the cut answer was billed too")

    def test_an_answer_without_audio_is_asked_for_once_more_and_then_names_the_reason(self):
        for name, (module, engine, call, good, silent) in self.routes.items():
            with self.subTest(name), patch.object(module, "build_opener") as build:
                build.return_value.open.side_effect = lambda *a, silent=silent, **k: silent()
                with self.assertRaises(AppError) as stopped:
                    call(engine)
                self.assertEqual((stopped.exception.code, stopped.exception.status, build.return_value.open.call_count),
                                 ("speech_refused", "blocked", 2))
                self.assertNotIn(KEY, str(stopped.exception) + json.dumps(stopped.exception.details))
                if name != "openrouter":
                    self.assertIn({"google": "I cannot say this", "elevenlabs": "Not spoken"}[name],
                                  stopped.exception.details["provider_message"])
                build.return_value.open.side_effect = [silent(), good()]
                self.assertTrue(call(engine).is_file(), "one empty answer costs one more request, not the episode")
        self.assertEqual(len(list(self.root.rglob("*.wav"))), 3)

    def test_a_garbled_turn_is_recorded_once_more_and_an_old_take_is_never_dropped_for_it(self):
        self.script = segments(("c1", "c1", "host_b", 400), ("c1", "c1", "host_a", 400))
        self.spoken = {s.segment_id: s.text for s in self.script}
        module, engine, call, _, _ = self.routes["elevenlabs"]
        with patch.object(module, "build_opener") as build:
            build.return_value.open.side_effect = [eleven_answer([10, 40]), eleven_answer([25, 25])]
            path = call(engine)
            self.assertEqual(build.return_value.open.call_count, 2)
            record = path.with_suffix(".json")
            # The same take as an earlier version would have cached it: one turn far too fast. It is played, not
            # bought again.
            data = json.loads(record.read_text(encoding="utf-8"))
            data["voice_segments"][0]["end_time_seconds"] = 5
            write_json(record, data)
            self.assertEqual(call(engine), path)
            self.assertEqual(build.return_value.open.call_count, 2)

    def test_square_brackets_of_the_script_are_said_not_performed(self):
        """ElevenLabs performs [words in square brackets]; in a script they are the text's own."""
        self.assertEqual(elevenlabs_speech.eleven_text("Er [der Autor] schrieb <sigh> „Teh [sic] Ende […]“ [...]"),
                         "Er (der Autor) schrieb [sighs] „Teh (sic) Ende …“ …")
        spoken = {**self.spoken, "s001": "Er [der Autor] kam."}
        key = elevenlabs_speech.passage_settings(self.script, spoken, VOICES, "de-DE")
        self.assertEqual(key["segments"][0]["spoken_text"], "Er [der Autor] kam.", "the cache key keeps the text as it is")


class NamedErrorTests(EngineCase):
    def test_every_route_names_the_segments_of_a_refused_passage(self):
        """2026-12-23: only invalid_speech named its segments; a passage the provider refuses for its content stopped
        the episode with advice about voices and models, and every resume met the same unnamed passage."""
        script = fixtures.example_script()
        first = script.segments[0].segment_id
        config = SimpleNamespace(language="de-DE", runtime=SimpleNamespace(tts_timeout_seconds=30))
        cases = [(speech, speech.run_gemini_tts, "openrouter_gemini_tts", {"host_a": "Aoede", "host_b": "Puck"},
                  "openrouter_speech_request"),
                 (google_speech, google_speech.run_google_tts, "google_gemini_tts", {"host_a": "Aoede", "host_b": "Puck"},
                  "google_speech_request"),
                 (elevenlabs_speech, elevenlabs_speech.run_elevenlabs_tts, "elevenlabs_tts", VOICES,
                  "elevenlabs_speech_request")]
        for module, run, provider, voices, code in cases:
            with self.subTest(provider), patch.object(module, "build_opener") as build:
                build.return_value.open.side_effect = lambda *a, **k: (_ for _ in ()).throw(HTTPError(
                    "https://example.invalid", 400, "refused", {}, io.BytesIO(b'{"error": {"message": "Blocked content"}}')))
                work = self.root / "projects/example" / provider
                work.mkdir(parents=True)
                with self.assertRaises(AppError) as stopped:
                    run(config, script, self.root / "projects/example", work,
                        AudioChoice(provider=provider, voices=voices), KEY)
                self.assertEqual(stopped.exception.code, code)
                self.assertRegex(str(stopped.exception), f"^(Abschnitt|Passage) {first}")
                self.assertEqual(stopped.exception.details["segment_ids"][0], first)

    def test_a_key_or_quota_error_keeps_its_message(self):
        found = in_passage(AppError("Key fehlt.", code="google_key_required", status="blocked"), ["s1", "s2"])
        self.assertEqual((str(found), found.details["segment_ids"]), ("Key fehlt.", ["s1", "s2"]))


class UsageTests(EngineCase):
    def test_every_billed_answer_counts_across_a_resume_and_a_take_from_the_cache_does_not(self):
        """2026-12-23: ElevenLabs' credits stood only in the cache record of the take that was kept; a refused take's
        credits were lost, and nothing showed the sum."""
        script = EpisodeScript(episode_id="ep_001", title="T", purpose="deep_dive",
                               chapters=[{"chapter_id": "c1", "title": "1"}],
                               segments=segments(*[("c1", "c1", "host_a" if n % 2 else "host_b", 500) for n in range(8)]))
        config = SimpleNamespace(language="de-DE", runtime=SimpleNamespace(tts_timeout_seconds=30))
        root, work = self.root / "projects/example", self.root / "projects/example/runs/run_1/synthesis/c1"
        work.mkdir(parents=True)
        choice = AudioChoice(provider="elevenlabs_tts", voices=VOICES)
        total = len(elevenlabs_speech.plan(script))
        self.assertGreater(total, 1)

        def spoken(request, *args, **kwargs):
            return eleven_answer([max(1.0, len(item["text"]) / 16) for item in json.loads(request.data)["inputs"]], "100")
        with patch.object(elevenlabs_speech, "build_opener") as build:
            opened = build.return_value.open
            opened.side_effect = [eleven_answer([0.2], "7", audio=False), *[HTTPError("https://example.invalid", 401, "no",
                                                                                     {}, io.BytesIO(b"{}"))]]
            with self.assertRaises(AppError):
                elevenlabs_speech.run_elevenlabs_tts(config, script, root, work, choice, KEY)
            opened.side_effect = spoken
            elevenlabs_speech.run_elevenlabs_tts(config, script, root, work, choice, KEY)
        usage = run_usage(root / "runs/run_1")
        self.assertEqual((usage["requests"], usage["refused"], usage["credits"]), (total + 1, 1, 7 + 100 * total))
        self.assertGreater(usage["characters"], sum(len(s.text) for s in script.segments))
        # What the takes cost, read from the cache as for a recording made before the usage was kept.
        rows = json.loads((work / "tts_report.json").read_text(encoding="utf-8"))
        write_json(root / "runs/run_1/tts_report.json", rows)
        self.assertEqual(recording_view(root, {"run_id": "run_1"}), {"speech_usage": None, "takes_credits": 100 * total})
        self.assertEqual(recording_view(root, {"run_id": "run_1", "speech_usage": usage, "takes_credits": 5}),
                         {"speech_usage": usage, "takes_credits": 5})
        # The same episode from the cache: nothing is asked for, so nothing is billed.
        again = root / "runs/run_2/synthesis/c1"
        again.mkdir(parents=True)
        elevenlabs_speech.run_elevenlabs_tts(config, script, root, again, choice, "")
        self.assertEqual(run_usage(root / "runs/run_2")["requests"], 0)

    def test_missing_or_damaged_files_give_no_figures_and_no_error(self):
        for report in (None, {}, {"run_id": "run_x"}, {"run_id": "../.."}, {"run_id": 3, "speech_usage": "x"}):
            self.assertEqual(recording_view(self.root, report), {"speech_usage": None, "takes_credits": None})
        write_json(self.root / "usage.json", {"not": "a list"})
        self.assertEqual(usage_sum(SpeechUsage(self.root / "usage.json").rows)["requests"], 0)
        usage = SpeechUsage()
        usage.answered(10, "abc")
        self.assertEqual(usage_sum(usage.rows), {"requests": 1, "refused": 1, "characters": 10, "seconds": 0, "credits": None})


if __name__ == "__main__":
    unittest.main()
