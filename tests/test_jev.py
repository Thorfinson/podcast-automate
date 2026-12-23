"""Jev as a second finder in the gap probe: the client, the cached scan and the merge. No request leaves a test."""
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from podcast_automate.errors import AppError
from podcast_automate.jev import (DECISIONS_ENDPOINT, JEV_HITS, JEV_MODEL, JevClient, SectionRefused,
                                  candidate_sections, known_answers, scan)
from podcast_automate.research_gap_probe import probe, settle
from tests.test_gap_probe import BIAS_GAP, F13_GAP, V3_BIAS_RULE, index

LONG_UNRELATED = ("The minimum deployment unit of the prefilling stage consists of four nodes with thirty-two "
                  "accelerators sharing one attention partition, and the decoding stage uses a larger unit of forty "
                  "nodes so that the routed experts can be spread over more devices.")
REFERENCES = "References\n" + "\n".join(f"[{n}] Some Author. A paper title. https://example.org/{n}" for n in range(5))


class Response:
    def __init__(self, body):
        self.body = json.dumps(body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, size=-1):
        return self.body


def refused(code, text="{}"):
    return HTTPError(DECISIONS_ENDPOINT, code, "refused", {}, io.BytesIO(text.encode()))


class ClientTests(unittest.TestCase):
    QUESTIONS = {"g0": {"type": "noul", "instructions": "i", "criteria": {"true": "t", "false": "f"}}}

    def test_a_request_carries_model_state_and_questions_and_the_key_only_in_its_header(self):
        sent = []

        def answer(request, timeout):
            sent.append(request)
            return Response({"answers": {"g0": {"type": "noul", "noul": 0.9}}, "usage": {"cost": 0.00002}})
        with patch("podcast_automate.jev.build_opener") as build:
            build.return_value.open.side_effect = answer
            answers, cost = JevClient("test-key").decide("A passage.", self.QUESTIONS)
        self.assertEqual((answers, cost), ({"g0": {"type": "noul", "noul": 0.9}}, 0.00002))
        request = sent[0]
        self.assertEqual(request.full_url, DECISIONS_ENDPOINT)
        self.assertEqual(json.loads(request.data), {"model": JEV_MODEL, "state": "A passage.", "questions": self.QUESTIONS})
        self.assertEqual(request.get_header("Authorization"), "Bearer test-key")
        self.assertNotIn(b"test-key", request.data)

    def test_a_rate_limit_is_asked_again_and_a_refusal_stops_with_its_reason(self):
        with patch("podcast_automate.jev.build_opener") as build, patch("podcast_automate.jev.time.sleep") as pause:
            build.return_value.open.side_effect = [refused(429), Response({"answers": {}, "usage": {"cost": 0}})]
            self.assertEqual(JevClient("test-key").decide("s", self.QUESTIONS), ({}, 0.0))
            self.assertEqual(pause.call_count, 1)
            for code, text, expected in ((401, "{}", "openrouter_key_required"), (402, "{}", "openrouter_credits"),
                                         (404, '{"error": "No endpoints: ZDR policy"}', "openrouter_privacy"),
                                         (400, "{}", "jev_unavailable")):
                build.return_value.open.side_effect = [refused(code, text)]
                with self.subTest(code=code), self.assertRaises(AppError) as stopped:
                    JevClient("test-key").decide("s", self.QUESTIONS)
                self.assertEqual(stopped.exception.code, expected)
            build.return_value.open.side_effect = [refused(503)] * 4
            with self.assertRaises(AppError) as silent:
                JevClient("test-key").decide("s", self.QUESTIONS)
            self.assertEqual(silent.exception.code, "jev_unavailable")

    def test_a_forbidden_request_is_read_by_openrouters_reason(self):
        """Geld S2 ep_016, 2026-11-13: a 403 stopped the probe at 7,854 of 9,999 requests as „Jev hat die Anfrage
        abgewiesen (HTTP 403)“, and nothing told a spent key limit from a blocked section (D-211)."""
        error = lambda message, **metadata: json.dumps({"error": {"code": 403, "message": message, "metadata": metadata}})
        with patch("podcast_automate.jev.build_opener") as build, patch("podcast_automate.jev.time.sleep") as pause:
            for text in (error("Key limit exceeded (monthly limit)", limit_source="openrouter_key_limit"),
                         error("Workspace budget reached", limit_source="openrouter_guardrail_budget"),
                         error("Key limit exceeded")):
                build.return_value.open.side_effect = [refused(403, text)]
                with self.subTest(text=text), self.assertRaises(AppError) as limit:
                    JevClient("test-key").decide("s", self.QUESTIONS)
                self.assertEqual(limit.exception.code, "openrouter_credits")
                self.assertIn(json.loads(text)["error"]["message"], str(limit.exception))
            for text in (error("Input was flagged", reasons=["violence"], flagged_input="A passage"),
                         error("Blocked by guardrail", patterns=["ignore previous instructions"]),
                         error("Your chosen model requires moderation and your input was flagged")):
                build.return_value.open.side_effect = [refused(403, text)]
                with self.subTest(text=text), self.assertRaises(SectionRefused) as blocked:
                    JevClient("test-key").decide("s", self.QUESTIONS)
                self.assertEqual(blocked.exception.reason, json.loads(text)["error"]["message"])
            # Any other refusal stops with OpenRouter's reason, without the key it may echo.
            build.return_value.open.side_effect = [refused(403, error("Region not supported for test-key"))]
            with self.assertRaises(AppError) as other:
                JevClient("test-key").decide("s", self.QUESTIONS)
            self.assertEqual(other.exception.code, "jev_unavailable")
            self.assertIn("Region not supported", str(other.exception))
            self.assertNotIn("test-key", str(other.exception))
            build.return_value.open.side_effect = [refused(403, "not json")]
            with self.assertRaises(AppError) as bare:
                JevClient("test-key").decide("s", self.QUESTIONS)
            self.assertEqual(bare.exception.code, "jev_unavailable")
            self.assertEqual(build.return_value.open.call_count, 8, "each 403 is asked once, never again")
            pause.assert_not_called()

    def test_an_answer_of_another_shape_is_asked_again_and_never_crashes_the_scan(self):
        # The decisions endpoint is OpenRouter's alpha; a list where the answers belong raised TypeError or
        # AttributeError, which no caller catches.
        with patch("podcast_automate.jev.build_opener") as build, patch("podcast_automate.jev.time.sleep"):
            build.return_value.open.side_effect = [Response({"answers": [1]}), Response([]),
                                                   Response({"answers": {"g0": "yes"}, "usage": "free"})]
            answers, cost = JevClient("test-key").decide("s", self.QUESTIONS)
        self.assertEqual((answers, cost, build.return_value.open.call_count), ({"g0": "yes"}, 0.0, 3))

        class Odd(Fake):
            def decide(self, state, questions):
                self.requests.append(sorted(questions))
                return {"g0": "yes"}, "free"
        corpus = index(LONG_UNRELATED)
        with tempfile.TemporaryDirectory() as folder:
            found, summary = scan(Odd({}), corpus, {"gap": "a missing thing"}, Path(folder) / "jev_scan.jsonl")
        self.assertEqual((found, summary["cost_usd"]), ({"gap": []}, 0.0))

    def test_without_a_key_nothing_is_sent(self):
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": ""}), patch("podcast_automate.jev.build_opener") as build:
            with self.assertRaises(AppError) as missing:
                JevClient().decide("s", self.QUESTIONS)
        self.assertEqual(missing.exception.code, "openrouter_key_required")
        build.assert_not_called()


class Fake:
    """Jev as the tests need it: a probability per (section text fragment, gap text), 0.05 otherwise."""

    def __init__(self, answers):
        self.answers, self.requests = answers, []

    def require_key(self):
        pass

    def decide(self, state, questions):
        self.requests.append(sorted(questions))
        return {name: {"type": "noul", "noul": next((p for (fragment, gap), p in self.answers.items()
                                                    if fragment in state and gap in question["instructions"]), 0.05)}
                for name, question in questions.items()}, 0.0001


class ScanTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = Path(folder.name) / "jev_scan.jsonl"
        self.corpus = index(LONG_UNRELATED, V3_BIAS_RULE, "Short heading", REFERENCES)

    def test_only_sections_that_can_hold_an_answer_are_asked(self):
        self.assertEqual([row[0] for row in candidate_sections(self.corpus)], ["src_v3#sec_001", "src_v3#sec_002"])

    def test_the_scan_batches_gaps_keeps_every_answer_and_resumes_without_asking_again(self):
        gaps = {f"gap_{n:02d}": f"missing thing number {n:02d}" for n in range(10)}
        gaps["gap_f13"] = F13_GAP
        client = Fake({("decrease the bias term", F13_GAP): 0.83})
        found, summary = scan(client, self.corpus, gaps, self.cache)
        self.assertEqual(len(client.requests), 4, "two sections, eleven gaps, eight to a request")
        self.assertEqual([(ref, p) for ref, _, p, _ in found["gap_f13"]], [("src_v3#sec_002", 0.83)])
        self.assertEqual(found["gap_00"], [], "below the threshold nothing is proposed")
        self.assertEqual((summary["sections"], summary["requests"], summary["model"]), (2, 4, JEV_MODEL))
        again, repeated = scan(Fake({}), self.corpus, gaps, self.cache)
        self.assertEqual((again, repeated["new_requests"], repeated["requests"]), (found, 0, 4))
        # A new gap is the only thing asked on the next scan.
        newcomer = Fake({})
        scan(newcomer, self.corpus, {**gaps, "gap_new": "another missing thing"}, self.cache)
        self.assertEqual(newcomer.requests, [["g0"], ["g0"]])

    def test_a_section_openrouter_refuses_is_left_out_and_not_asked_again(self):
        """D-211: a moderation or guardrail block of one section's text left the whole probe stopped; Jev only
        proposes sections to read and the word search still covers it, so the scan goes on without it."""
        class Refusing(Fake):
            def decide(self, state, questions):
                if "decrease the bias term" in state:
                    self.requests.append(sorted(questions))
                    raise SectionRefused("Input was flagged")
                return super().decide(state, questions)
        gaps = {"gap_f13": F13_GAP, "gap_other": "another missing thing"}
        client = Refusing({("minimum deployment unit", F13_GAP): 0.4})
        found, summary = scan(client, self.corpus, gaps, self.cache)
        self.assertEqual(len(client.requests), 2)
        self.assertEqual([ref for ref, _, _, _ in found["gap_f13"]], ["src_v3#sec_001"])
        self.assertEqual((summary["refused_sections"], summary["requests"]), (1, 2))
        rows = [json.loads(line) for line in self.cache.read_text(encoding="utf-8").splitlines()]
        self.assertIn({"reference": "src_v3#sec_002", "gaps": {}, "refused": ["gap_f13", "gap_other"],
                       "reason": "Input was flagged"}, rows)
        # Resumed, neither the answered nor the refused section is asked again, and the refusal still counts.
        again = Refusing({})
        _, repeated = scan(again, self.corpus, gaps, self.cache)
        self.assertEqual((again.requests, repeated["refused_sections"], repeated["new_requests"]), ([], 1, 0))

    def test_above_the_ceiling_each_gap_is_asked_about_its_best_ranked_sections_only(self):
        """Orlagau, 2026-10-09: 81,010 sections and 33 gaps made 405,050 requests. Above MAX_REQUESTS a gap is asked
        about the sections the probe's words rank first, and a resumed scan proposes only what was asked."""
        corpus = index(V3_BIAS_RULE, *(f"{LONG_UNRELATED} Variant {n}." for n in range(3)))
        gaps = {"gap_bias": BIAS_GAP, "gap_unit": "The size of the minimum deployment unit for decoding is missing."}
        everything = Fake({("Variant 2", BIAS_GAP): 0.9, ("decrease the bias term", BIAS_GAP): 0.83})
        _, full = scan(everything, corpus, gaps, self.cache)
        self.assertEqual(full["requests"], 4, "four sections, two gaps in one request each")
        self.cache.unlink()
        client = Fake(everything.answers)
        with patch("podcast_automate.jev.MAX_REQUESTS", 2):
            found, summary = scan(client, corpus, gaps, self.cache)
        self.assertEqual((len(client.requests), summary["requests"], summary["max_requests"]), (2, 2, 2))
        self.assertEqual([ref for ref, *_ in found["gap_bias"]], ["src_v3#sec_001"],
                         "the bias section ranks first for its gap; the variant is not asked about it")
        # Answers cached by an unlimited scan propose nothing that the ceiling did not ask.
        scan(Fake(everything.answers), corpus, gaps, self.cache)
        with patch("podcast_automate.jev.MAX_REQUESTS", 2):
            resumed, again = scan(Fake({}), corpus, gaps, self.cache)
        self.assertEqual((resumed, again["new_requests"]), (found, 0))

    def test_a_resumed_scan_counts_the_requests_and_money_of_its_whole_cache(self):
        """Review of 2026-11-14: a scan stopped and resumed counted only the requests after the resume, so the money of
        the part before the stop never reached the run's spending (Geld S2 ep_016 stopped at 7,854 of 9,999)."""
        gaps = {f"gap_{n:02d}": f"missing thing number {n:02d}" for n in range(10)}
        gaps["gap_f13"] = F13_GAP

        class Stopping(Fake):
            def decide(self, state, questions):
                if len(self.requests) == 2:
                    raise AppError("Jev antwortet nicht.", code="jev_unavailable", status="blocked")
                return super().decide(state, questions)
        with patch("podcast_automate.jev.WORKERS", 1), self.assertRaises(AppError):
            scan(Stopping({}), self.corpus, gaps, self.cache)
        rows = [json.loads(line) for line in self.cache.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([row["cost"] for row in rows], [0.0001, 0.0001], "each answer keeps what it cost")
        resumed = Fake({})
        _, summary = scan(resumed, self.corpus, gaps, self.cache)
        self.assertEqual((len(resumed.requests), summary["new_requests"], summary["requests"]), (2, 2, 4))
        self.assertAlmostEqual(summary["cost_usd"], 0.0004)

    def test_a_line_a_hard_stop_cut_off_is_asked_again_and_does_not_end_the_run(self):
        """2026-12-23 review: a worker killed while it wrote an answer left half a line, and every resume of the run
        stopped on it."""
        gaps = {"gap_f13": F13_GAP}
        found, whole = scan(Fake({("decrease the bias term", F13_GAP): 0.83}), self.corpus, gaps, self.cache)
        self.assertEqual(whole["requests"], 2)
        lines = self.cache.read_text(encoding="utf-8").splitlines()
        cut = next(line for line in lines if "sec_002" in line)
        kept = next(line for line in lines if line != cut)
        self.cache.write_bytes((kept + "\n" + cut[:len(cut) // 2]).encode())
        client = Fake({("decrease the bias term", F13_GAP): 0.83})
        again, summary = scan(client, self.corpus, gaps, self.cache)
        self.assertEqual((again, len(client.requests), summary["requests"]), (found, 1, 2))
        self.assertEqual(json.loads(self.cache.read_text(encoding="utf-8").splitlines()[-1])["reference"], "src_v3#sec_002",
                         "the new answer has a line of its own")
        resumed = Fake({})
        scan(resumed, self.corpus, gaps, self.cache)
        self.assertEqual(resumed.requests, [])

    def test_the_answers_of_another_run_of_the_research_are_not_paid_for_again(self):
        """2026-12-23 review: 73 scans of four researches had asked the same questions about the same sections, for
        43.4 USD, one scan per script run."""
        gaps = {"gap_f13": F13_GAP, "gap_other": "another missing thing"}
        found, first = scan(Fake({("decrease the bias term", F13_GAP): 0.83}), self.corpus, gaps, self.cache)
        cache = self.cache.with_name("later.jsonl")
        client = Fake({})
        again, summary = scan(client, self.corpus, {**gaps, "gap_new": "a gap only this run asks about"}, cache,
                              known=known_answers([self.cache], {"src_v3"}))
        self.assertEqual({gap: again[gap] for gap in gaps}, found)
        self.assertEqual(client.requests, [["g0"], ["g0"]], "only the new gap is asked")
        self.assertEqual((summary["requests"], summary["reused_answers"]), (2, 4))
        self.assertAlmostEqual(summary["cost_usd"], 0.0002, msg="what another run paid is not this run's money")
        self.assertEqual(first["requests"], 2)
        # A source the research does not hold (a supplement of that run) may read otherwise here, so it is asked.
        self.assertEqual(known_answers([self.cache], {"src_other"}), ({}, set()))

    def test_a_scan_whose_requests_are_all_refused_stops_instead_of_leaving_every_section_out(self):
        """Review of 2026-11-14: a refusal of every request (a setting at OpenRouter, not one section's text) left every
        section out as refused, the scan reported itself complete, and a resume never asked them again."""
        class Blocked(Fake):
            def decide(self, state, questions):
                self.requests.append(sorted(questions))
                raise SectionRefused("Blocked by guardrail")
        gaps = {"gap_f13": F13_GAP}
        client = Blocked({})
        with self.assertRaises(AppError) as stopped:
            scan(client, self.corpus, gaps, self.cache)
        self.assertEqual(stopped.exception.code, "jev_unavailable")
        self.assertIn("Blocked by guardrail", str(stopped.exception))
        self.assertFalse(self.cache.exists() and self.cache.read_text(encoding="utf-8").strip(),
                         "nothing is recorded as refused before a request was answered")
        # A refusal recorded by an earlier version before any answer is asked again.
        self.cache.write_text(json.dumps({"reference": "src_v3#sec_001", "gaps": {}, "refused": ["gap_f13"],
                                          "reason": "Blocked by guardrail"}) + "\n", encoding="utf-8")
        working = Fake({})
        _, summary = scan(working, self.corpus, gaps, self.cache)
        self.assertEqual((len(working.requests), summary["refused_sections"]), (2, 0))

    def test_a_refusal_before_the_first_answer_counts_for_its_section_once_another_is_answered(self):
        corpus = index(V3_BIAS_RULE, LONG_UNRELATED)

        class Refusing(Fake):
            def decide(self, state, questions):
                if "decrease the bias term" in state:
                    self.requests.append(sorted(questions))
                    raise SectionRefused("Input was flagged")
                return super().decide(state, questions)
        client = Refusing({})
        _, summary = scan(client, corpus, {"gap_f13": F13_GAP}, self.cache)
        self.assertEqual((len(client.requests), summary["refused_sections"]), (2, 1))
        rows = [json.loads(line) for line in self.cache.read_text(encoding="utf-8").splitlines()]
        self.assertIn({"reference": "src_v3#sec_001", "gaps": {}, "refused": ["gap_f13"], "reason": "Input was flagged"},
                      rows)


class MergeTests(unittest.TestCase):
    def test_a_german_gap_the_words_miss_gets_jev_proposals_to_read(self):
        """The audit's own case: the term probe finds nothing (test_gap_probe), Jev names the section."""
        proposal = [("src_v3#sec_002", "DeepSeek-V3 Technical Report", 0.83, V3_BIAS_RULE[:400])]
        rows = probe(index(LONG_UNRELATED, V3_BIAS_RULE), {"gap_f13": F13_GAP}, proposals={"gap_f13": proposal})
        self.assertEqual(rows[0]["status"], "hits_unread")
        self.assertEqual([(hit["reference"], hit["via"], hit["probability"]) for hit in rows[0]["hits"]],
                         [("src_v3#sec_002", "jev", 0.83)])
        self.assertEqual(settle(rows[0], read_refs=["src_v3#sec_002"])["status"], "hits_read_confirmed")

    def test_proposals_the_words_found_are_not_repeated_and_stay_bounded(self):
        sections = [V3_BIAS_RULE] + [f"{LONG_UNRELATED} Variant {n}." for n in range(8)]
        proposals = [(f"src_v3#sec_{n:03d}", "t", 0.9 - n / 100, "p") for n in range(1, 10)]
        rows = probe(index(*sections), {"gap": "The rule that updates the bias term of an overloaded expert."},
                     proposals={"gap": proposals})
        hits = rows[0]["hits"]
        self.assertEqual(hits[0]["reference"], "src_v3#sec_001")
        self.assertNotIn("via", hits[0], "the words found it first")
        self.assertEqual([hit["reference"] for hit in hits[1:]], [f"src_v3#sec_{n:03d}" for n in range(2, 2 + JEV_HITS)])


if __name__ == "__main__":
    unittest.main()
