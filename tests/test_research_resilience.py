"""The research step neither dead-ends nor hangs: accepted gaps, re-asked receipts, refunds, stalls, isolation."""
import contextlib
import copy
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
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from pydantic import ValidationError

from podcast_automate.call_activity import contract_rejection
from podcast_automate.claude_code import ClaudeCodeAdapter, prompt_limit
from podcast_automate.cli import main
from podcast_automate.codex import CodexAdapter
from podcast_automate.errors import AppError
from podcast_automate.models import ResearchLimits, RunManifest, RuntimeSettings, TextProbeOutput, TopicBrief, now
from podcast_automate.provider_pool import AdapterPool
from podcast_automate.question_dependencies import revalidate
from podcast_automate.question_research import QuestionResearch
from podcast_automate.research import reconcile_budget, reserve_call
from podcast_automate.research_ledger import load_index, read_value, save_value
from podcast_automate.research_models import SourceIndex
from podcast_automate.research_quality import ResearchAssessment
from podcast_automate.research_tasks import AnswerReview, QuestionPlan, QuestionSearch, ReopenPlan, ResearchDecision
from podcast_automate.run_budget import (accepted_gaps, approve_criterion_gap, approve_fresh_attempts, approve_research_gap,
                                        approve_research_retry, stuck_calls,
                                        residual_finish,
                                        criterion_gaps, dispute_decisions, effective_limits,
                                         retry_requests)
from podcast_automate.sources import download, extract, import_failure, pdf_failure, public_url
from podcast_automate.storage import digest, init_project, read_yaml, write_json, write_yaml
from podcast_automate.studio import make_server, read_json
from podcast_automate.studio_progress import disputed_objection, disputed_objections, research_progress
from podcast_automate.text_settings import auto_candidates
from tests import research_fixtures as fixtures
from tests.research_fixtures import composed_generation
from tests.question_fixtures import answer_for, complete_fixture_response, decision, question_response, task_value
from tests.test_codex_stream import SERVER, Result
from tests.test_provider_pool import QuotaFakes
# The module, not the class: a TestCase imported by name would be collected and run a second time here.
from tests import test_question_research
from tests.test_question_research import failing_follow_up
from podcast_automate.research_quality import FollowUpAssessment

INPUT_HASH = "a" * 64


class WorkflowCase(unittest.TestCase):
    """The question-workflow harness plus a run manifest, so run-bound approvals can be written."""

    def setUp(self):
        self.fixture = test_question_research.QuestionResearchTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root, self.work = self.fixture.root, self.fixture.work
        write_yaml(self.work / "run_manifest.yaml", RunManifest(run_id="run_test", kind="research", project_hash="0" * 64,
                                                                input_hash=INPUT_HASH, stages={}).model_dump(mode="json"))

    def engine(self):
        f = self.fixture
        return QuestionResearch(f.root, f.work, f.config, f.model,
                                lambda activity: write_json(f.work / "research_activity.json", {"activity": activity}),
                                accepted=lambda: accepted_gaps(f.work, INPUT_HASH),
                                retries=lambda: retry_requests(f.work, INPUT_HASH),
                                access_gaps=lambda: criterion_gaps(f.work, INPUT_HASH))

    def run_engine(self):
        engine = self.engine()
        engine.run(self.fixture.discovery, self.fixture.index)
        return engine

    def calls(self, schema):
        return sum(c[0] is schema for c in self.fixture.calls)

    def block_empirical_task(self):
        def separate(prompt, schema, payload, kwargs):
            if schema is QuestionPlan:
                return QuestionPlan(tasks=[task_value(), task_value("task_empirical", "empirical")])
            if schema is ResearchDecision and payload["task"]["kind"] == "empirical":
                return decision("blocked")
        self.fixture.hook = separate
        with self.assertRaises(AppError) as blocked:
            self.run_engine()
        self.assertEqual(blocked.exception.code, "research_questions_blocked")


class RetryRequestTests(WorkflowCase):
    def test_a_requested_new_attempt_reopens_the_task_with_the_hint_and_a_fresh_allowance(self):
        def plan_with_dependent(prompt, schema, payload, kwargs):
            if schema is QuestionPlan:
                return QuestionPlan(tasks=[task_value(), task_value("task_empirical", "empirical"),
                                           dict(task_value("task_follow", "empirical"), depends_on=["task_empirical"])])
            if schema is ResearchDecision and payload["task"]["kind"] == "empirical":
                return decision("blocked")
        self.fixture.hook = plan_with_dependent
        with self.assertRaises(AppError) as blocked:
            self.run_engine()
        self.assertEqual(blocked.exception.code, "research_questions_blocked")
        state = read_value(self.work / "question_research/state.json")
        self.assertEqual(state["tasks"]["task_empirical"]["status"], "blocked")
        self.assertEqual(state["tasks"]["task_follow"]["outcome"], "prerequisite_block")
        used_steps = state["tasks"]["task_empirical"]["step"]
        with self.assertRaises(AppError):
            approve_research_retry(self.root, "run_test", "task_definition")  # verified, never retried
        with self.assertRaises(AppError):
            approve_research_retry(self.root, "run_test", "task_unknown")
        with self.assertRaises(AppError):
            approve_research_retry(self.root, "run_test", "task_follow")  # waits for its prerequisite, not a gap
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["approve", str(self.root), "--run-id", "run_test", "--retry", "task_empirical",
                         "--hint", "Read the original paper", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue())["retry_request"]["task_id"], "task_empirical")
        # Adoption happens at the start of the next resume, before any task call.
        engine = self.engine()
        engine.initialise(self.fixture.discovery, self.fixture.index, None, ())
        self.assertEqual(engine.adopt_retries(), ["task_empirical"])
        row = engine.state["tasks"]["task_empirical"]
        self.assertEqual((row["status"], row["outcome"], row["no_progress"], row["fallbacks"], row["retries"]),
                         ("researching", None, 0, 0, 1))
        self.assertEqual(row["step"], used_steps, "the saved step folders stay valid")
        self.assertEqual((engine.step_limit(row) - used_steps, row["extra_web_attempts"]),
                         (engine.state["limits"]["steps_per_question"], engine.state["limits"]["web_attempts"]))
        # A run started now takes 15 steps per working pass into its state (D-171); one started before keeps its 10.
        self.assertEqual(engine.state["limits"]["steps_per_question"], 15)
        self.assertIn("Note from the editor: Read the original paper", row["feedback"])
        self.assertEqual(engine.state["tasks"]["task_follow"]["status"], "pending")
        self.assertEqual(engine.adopt_retries(), [], "one request is adopted once")
        # The public ledger names the adopted request, so the Studio can tell it from a new block.
        public = json.loads((self.work / "research_questions.json").read_text(encoding="utf-8"))
        empirical = next(r for r in public["questions"] if r["id"] == "task_empirical")
        self.assertEqual(empirical["retry_adopted"], retry_requests(self.work, INPUT_HASH)["task_empirical"]["requested_at"])

    def test_each_new_attempt_gets_the_steps_of_a_new_question_and_no_more(self):
        """Review 2026-12-23: every attempt added a pass to the ones granted before, used or not, and a revalidation
        that began again at step 0 kept them all."""
        self.block_empirical_task()
        engine = self.engine()
        engine.initialise(self.fixture.discovery, self.fixture.index, None, ())
        row, allowance = engine.state["tasks"]["task_empirical"], engine.state["limits"]["steps_per_question"]
        for step in (3, 7):
            row.update(status="blocked", outcome="evidence_block", step=step)
            engine.reopen_task(row, activity="New attempt", feedback=[])
            self.assertEqual(engine.step_limit(row) - row["step"], allowance)
        row.update(status="verified", answer=engine.state["tasks"]["task_definition"]["answer"])
        revalidate(row)
        self.assertEqual((row["step"], engine.step_limit(row)), (0, allowance))

    def test_the_new_attempt_runs_and_a_second_block_waits_for_a_new_request(self):
        self.block_empirical_task()
        approve_research_retry(self.root, "run_test", "task_empirical", "Try again")
        decisions = self.calls(ResearchDecision)
        # Still blocked by the reader: the run spends new steps, blocks again and is not reopened on its own.
        with self.assertRaises(AppError) as again:
            self.run_engine()
        self.assertEqual(again.exception.code, "research_questions_blocked")
        self.assertGreater(self.calls(ResearchDecision), decisions, "the requested attempt was made")
        state = read_value(self.work / "question_research/state.json")
        self.assertEqual((state["tasks"]["task_empirical"]["status"], state["tasks"]["task_empirical"]["retries"]), ("blocked", 1))
        repeated = self.calls(ResearchDecision)
        with self.assertRaises(AppError):
            self.run_engine()
        self.assertEqual(self.calls(ResearchDecision), repeated, "a resume never repeats a failed attempt on its own")
        # A new request, and this time the reader answers: the task closes and the dossier completes.
        approve_research_retry(self.root, "run_test", "task_empirical")

        def answer_now(prompt, schema, payload, kwargs):
            if schema is QuestionPlan:
                return QuestionPlan(tasks=[task_value(), task_value("task_empirical", "empirical")])
            if schema is ResearchDecision and payload["task"]["kind"] == "empirical":
                return decision("answer", answer=answer_for(self.fixture.ref))
        self.fixture.hook = answer_now
        engine = self.run_engine()
        self.assertEqual(engine.state["phase"], "completed")
        self.assertEqual((engine.state["tasks"]["task_empirical"]["status"], engine.state["tasks"]["task_empirical"]["retries"]),
                         ("verified", 2))


class AccessGapTests(WorkflowCase):
    REFUSED = "https://publisher.example/chapter"

    def test_a_criterion_whose_source_refused_retrieval_is_accepted_and_the_rest_is_still_judged(self):
        self.fixture.index = SourceIndex(sources=self.fixture.index.sources, failures=[
            {"source": self.REFUSED, "reason": "Quellenabruf fehlgeschlagen (HTTP 403).", "code": "source_download_failed"},
            {"source": "https://publisher.example/moved", "reason": "Quellenabruf fehlgeschlagen (HTTP 404).",
             "code": "source_download_failed"}])
        prompts = []

        def flow(prompt, schema, payload, kwargs):
            prompts.append((schema, payload["task"]["id"] if "task" in payload else "", prompt))
            if schema is QuestionPlan:
                return QuestionPlan(tasks=[task_value(), task_value("task_empirical", "empirical")])
            if schema is ResearchDecision and payload["task"]["kind"] == "empirical":
                if "answer" in payload["allowed_actions"]:
                    return decision("answer", answer=answer_for(self.fixture.ref))
                return decision("search_web", web_queries=["the chapter itself"])
            if schema is AnswerReview and payload["task"]["id"] == "task_empirical":
                # The reviewer still judges the criterion; only with the accepted gap is the rest enough.
                passed = [g["criterion"] for g in payload.get("accepted_access_gaps", [])] == [0]
                return AnswerReview(criteria=[dict(index=0, passed=passed, reason="The figure is only in the refused chapter.")],
                                    supported=True, source_adequacy=True, issues=[])
        self.fixture.hook = flow
        with self.assertRaises(AppError) as blocked:
            self.run_engine()
        self.assertEqual(blocked.exception.code, "research_questions_blocked")
        public = json.loads((self.work / "research_questions.json").read_text(encoding="utf-8"))
        self.assertEqual([row["url"] for row in public["blocked_sources"]], [self.REFUSED])
        for task_id, criterion, source in (("task_definition", 0, self.REFUSED),      # verified, nothing to narrow
                                           ("task_unknown", 0, self.REFUSED),
                                           ("task_empirical", 1, self.REFUSED),       # the task has one criterion
                                           ("task_empirical", 0, "https://publisher.example/moved"),  # 404: not a refusal
                                           ("task_empirical", 0, "https://elsewhere.example/")):
            with self.subTest(task=task_id, criterion=criterion, source=source), self.assertRaises(AppError) as refused:
                approve_criterion_gap(self.root, "run_test", task_id, criterion, source)
            self.assertEqual(refused.exception.code, "invalid_gap_approval")
        self.assertEqual(criterion_gaps(self.work, INPUT_HASH), [])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["approve", str(self.root), "--run-id", "run_test", "--access-gap", "task_empirical", "0",
                         "--blocked-source", self.REFUSED, "--reason", "Publisher login only", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue())["access_gap"]["evidence"], "Quellenabruf fehlgeschlagen (HTTP 403).")
        # Repeating the approval is harmless.
        approve_criterion_gap(self.root, "run_test", "task_empirical", 0, self.REFUSED)
        self.assertEqual(len(criterion_gaps(self.work, INPUT_HASH)), 1)
        # The Studio shows the decision at once; the resume adopts it.
        shown = research_progress(self.root, read_yaml(self.work / "run_manifest.yaml"))["research_questions"]
        row = next(r for r in shown["questions"] if r["id"] == "task_empirical")
        self.assertEqual((row["access_gap_requested"], [g["criterion"] for g in row["requested_access_gaps"]]), (True, [0]))
        self.assertEqual(shown["phase"], "questions", "the only blocked question is decided")
        before = len(prompts)
        # The reader resubmits its earlier answer unchanged: it failed under the old criterion, and the
        # narrowed one reviews it once more instead of refusing it as a repeat.
        engine = self.run_engine()
        self.assertEqual(engine.state["phase"], "completed")
        row = engine.state["tasks"]["task_empirical"]
        self.assertEqual((row["status"], [g["criterion"] for g in row["access_gaps"]]), ("verified", [0]))
        gap_limits = [item["text"] for item in row["verification"]["limitations"] if item["kind"] == "accepted_access_gap"]
        self.assertEqual(len(gap_limits), 1)
        self.assertIn(self.REFUSED, gap_limits[0])
        self.assertIn("Publisher login only", gap_limits[0])
        # The narrowed criterion reaches the reader and the reviewer of that task, and no other prompt.
        after = prompts[before:]
        reader = [p for schema, task, p in after if schema is ResearchDecision and task == "task_empirical"]
        review = [p for schema, task, p in after if schema is AnswerReview and task == "task_empirical"]
        self.assertTrue(reader and all("accepted_access_gaps lists acceptance criteria the editor accepted" in p for p in reader))
        self.assertTrue(review and all("does not count against source_adequacy" in p for p in review))
        self.assertFalse(any("accepted_access_gaps" in p for schema, task, p in prompts if task == "task_definition"))
        self.assertIn(self.REFUSED, (self.work / "research_quality.md").read_text(encoding="utf-8"))
        # A resumed run stays complete without new calls.
        calls = len(self.fixture.calls)
        self.assertEqual(self.run_engine().state["phase"], "completed")
        self.assertEqual(len(self.fixture.calls), calls)


class AcceptedGapTests(WorkflowCase):
    def test_blocked_task_can_be_accepted_as_gap_and_the_dossier_completes_without_it(self):
        self.block_empirical_task()
        with self.assertRaises(AppError):
            approve_research_gap(self.root, "run_test", "task_definition")  # verified, never skipped
        with self.assertRaises(AppError):
            approve_research_gap(self.root, "run_test", "task_unknown")
        decisions = self.calls(ResearchDecision)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["approve", str(self.root), "--run-id", "run_test", "--accept-gap", "task_empirical",
                         "--reason", "Not needed for this episode", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue())["gap_approval"]["task_id"], "task_empirical")
        engine = self.run_engine()
        self.assertEqual(engine.state["phase"], "completed")
        self.assertEqual(self.calls(ResearchDecision), decisions, "an accepted gap is never researched again")
        row = engine.state["tasks"]["task_empirical"]
        self.assertEqual((row["status"], row["outcome"], row["accepted_gap"]["reason"]),
                         ("blocked", "accepted_gap", "Not needed for this episode"))
        report = json.loads((self.work / "research_quality_gate.json").read_text(encoding="utf-8"))
        self.assertTrue(report["passed"])
        self.assertEqual([g["task_id"] for g in report["accepted_gaps"]], ["task_empirical"])
        saved = json.loads((self.work / "complete_research/accepted_gaps.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["gaps"][0]["task_id"], "task_empirical")
        self.assertIn("Akzeptierte Lücken", (self.work / "research_quality.md").read_text(encoding="utf-8"))
        public = json.loads((self.work / "research_questions.json").read_text(encoding="utf-8"))
        self.assertEqual((public["blocked"], public["accepted"], public["phase"]), (0, 1, "completed"))
        # Repeating the approval is harmless; a resumed run stays complete without new calls.
        approve_research_gap(self.root, "run_test", "task_empirical")
        calls = len(self.fixture.calls)
        self.assertEqual(self.run_engine().state["phase"], "completed")
        self.assertEqual(len(self.fixture.calls), calls)

    def test_a_decision_on_a_question_never_searched_comes_before_its_owed_web_search(self):
        """Review 2026-12-23: a question blocked under the old rule without a web attempt was searched on the resume
        although the editor had accepted it as a gap, and an editor's new attempt lost its hint to that search."""
        self.block_empirical_task()
        state = read_value(self.work / "question_research/state.json")
        state["tasks"]["task_empirical"].update(web_attempts=0, fallbacks=2, outcome="evidence_block")
        for decide in ("gap", "retry"):
            with self.subTest(decide=decide):
                save_value(self.work / "question_research/state.json", copy.deepcopy(state))
                if decide == "gap":
                    approve_research_gap(self.root, "run_test", "task_empirical", "Not needed.")
                else:
                    (self.work / "gap_approvals.json").unlink()
                    approve_research_retry(self.root, "run_test", "task_empirical", "Read the original paper")
                engine = self.engine()
                with patch.object(engine, "research_tasks", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    engine.run(self.fixture.discovery, self.fixture.index)
                row = engine.state["tasks"]["task_empirical"]
                if decide == "gap":
                    self.assertEqual((row["status"], row["outcome"]), ("blocked", "accepted_gap"))
                else:
                    self.assertEqual((row["status"], row["fallbacks"]), ("researching", 0))
                    self.assertIn("Note from the editor: Read the original paper", row["feedback"])

    def test_a_synthesis_goes_on_without_a_prerequisite_accepted_as_a_gap(self):
        # Ontologies, 2026-09-30: the closing question hung on 48 tasks, and one accepted gap among them would block it.
        gaps = []

        def flow(prompt, schema, payload, kwargs):
            if schema is QuestionPlan:
                return QuestionPlan(tasks=[task_value(), task_value("task_empirical", "empirical"),
                                           dict(task_value("task_follow", "mechanism"), depends_on=["task_empirical"]),
                                           dict(task_value("task_summary", "synthesis"),
                                                depends_on=["task_definition", "task_empirical"])])
            if schema is ResearchDecision and payload["task"]["kind"] == "empirical":
                return decision("blocked")
            if schema in {ResearchDecision, AnswerReview} and payload["task"]["id"] == "task_summary":
                gaps.append(payload.get("prerequisite_gaps"))
        self.fixture.hook = flow
        with self.assertRaises(AppError) as blocked:
            self.run_engine()
        self.assertEqual(blocked.exception.code, "research_questions_blocked")
        state = read_value(self.work / "question_research/state.json")
        self.assertEqual([state["tasks"][t]["outcome"] for t in ("task_follow", "task_summary")], ["prerequisite_block"] * 2)
        self.assertEqual(gaps, [], "nothing is summarised while the prerequisite is only blocked")
        approve_research_gap(self.root, "run_test", "task_empirical", "Kein Test nötig")
        with self.assertRaises(AppError) as again:
            self.run_engine()
        self.assertEqual(again.exception.code, "research_questions_blocked", "any other dependent still needs its prerequisite")
        state = read_value(self.work / "question_research/state.json")
        summary = state["tasks"]["task_summary"]
        self.assertEqual((summary["status"], list(summary["verification"]["prerequisite_hashes"])), ("verified", ["task_definition"]))
        self.assertEqual(state["tasks"]["task_follow"]["outcome"], "prerequisite_block")
        self.assertTrue(gaps and all(g == [{"task_id": "task_empirical", "question": "What is energy?", "reason": "Kein Test nötig"}]
                                     for g in gaps), "the reader and the review are told which prerequisite is missing")
        # The resume accepts the verified synthesis beside its gap instead of calling the checkpoint inconsistent.
        approve_research_gap(self.root, "run_test", "task_follow", "Folgt aus der Lücke")
        self.assertEqual(self.run_engine().state["phase"], "completed")

    def test_an_evidence_block_after_a_failed_review_takes_the_same_gap_approval_path(self):
        def flow(prompt, schema, payload, kwargs):
            if schema is QuestionPlan:
                return QuestionPlan(tasks=[task_value(), task_value("task_empirical", "empirical")])
            if schema is ResearchDecision and payload["task"]["kind"] == "empirical":
                if "answer" in payload["allowed_actions"]:
                    return decision("answer", answer=answer_for(self.fixture.ref))
                return decision("search_web", web_queries=["independent empirical test"])
            if schema is AnswerReview and payload["task"]["id"] == "task_empirical":
                return AnswerReview(criteria=[dict(index=0, passed=False, reason="No empirical test among the passages.")],
                                    supported=True, source_adequacy=True, issues=[])
        self.fixture.hook = flow
        with self.assertRaises(AppError) as blocked:
            self.run_engine()
        self.assertEqual(blocked.exception.code, "research_questions_blocked")
        state = read_value(self.work / "question_research/state.json")
        self.assertEqual((state["tasks"]["task_empirical"]["status"], state["tasks"]["task_empirical"]["outcome"]),
                         ("blocked", "evidence_block"))
        self.assertEqual(state["tasks"]["task_definition"]["status"], "verified")
        decisions = self.calls(ResearchDecision)
        approve_research_gap(self.root, "run_test", "task_empirical", "No empirical test exists for this fixture.")
        engine = self.run_engine()
        self.assertEqual(engine.state["phase"], "completed")
        self.assertEqual(self.calls(ResearchDecision), decisions)
        self.assertEqual(engine.state["tasks"]["task_empirical"]["outcome"], "accepted_gap")
        public = json.loads((self.work / "research_questions.json").read_text(encoding="utf-8"))
        self.assertEqual((public["blocked"], public["accepted"], public["phase"]), (0, 1, "completed"))

    def test_objections_that_only_concern_an_accepted_gap_finish_with_them_on_record(self):
        self.block_empirical_task()
        approve_research_gap(self.root, "run_test", "task_empirical", "Out of scope for now")
        decisions = self.calls(ResearchDecision)

        def object_to_gap(prompt, schema, payload, kwargs):
            if schema is ResearchAssessment:
                report = fixtures.assessment_from_prompt(prompt)
                report.requirements[0].explanation = False
                report.requirements[0].reason = "The empirical check is still absent."
                return report
            if schema is ReopenPlan:
                return ReopenPlan(routes=[dict(index=i, task_ids=["task_empirical"], reason="Only the accepted gap.")
                                          for i in range(len(payload["objections"]))])
        self.fixture.hook = object_to_gap
        engine = self.run_engine()
        self.assertEqual(engine.state["phase"], "completed")
        self.assertEqual(engine.state["tasks"]["task_definition"]["status"], "verified")
        self.assertEqual(self.calls(ResearchDecision), decisions)
        report = json.loads((self.work / "research_quality_gate.json").read_text(encoding="utf-8"))
        self.assertTrue(report["passed"] and report["passed_with_accepted_gaps"])
        self.assertIn("empirical check", " ".join(report["residual_objections"]))
        self.assertTrue(engine.state["accepted_gap_objections"])
        self.assertIn("Verbliebene Prüfeinwände", (self.work / "research_quality.md").read_text(encoding="utf-8"))

    def test_objections_against_a_verified_task_still_reopen_it_beside_an_accepted_gap(self):
        self.block_empirical_task()
        approve_research_gap(self.root, "run_test", "task_empirical")
        drafts = []

        def object_to_definition(prompt, schema, payload, kwargs):
            if schema is ResearchAssessment:
                report = fixtures.assessment_from_prompt(prompt)
                report.requirements[0].explanation = False
                report.requirements[0].reason = "The definition lacks its stated scope."
                return report
            if schema is FollowUpAssessment:
                return failing_follow_up(payload, reason="The definition lacks its stated scope.")
            if schema is ReopenPlan:
                return ReopenPlan(routes=[dict(index=i, task_ids=["task_definition"], reason="Scope missing.")
                                          for i in range(len(payload["objections"]))])
            if schema is ResearchDecision and payload["task"]["kind"] == "definition":
                drafts.append(1)
                answer = answer_for(self.fixture.ref)
                answer.summary += f" Revision {len(drafts)}."
                return decision("answer", answer=answer)
        self.fixture.hook = object_to_definition
        # Both reworks are still spent on the objection; after them it is noted against the last verified answer and
        # the run completes (keep_spent_answers, the user's choice of 2026-10-02), while the accepted gap stays a gap.
        self.run_engine()
        state = self.engine_state()
        self.assertEqual(len(state["tasks"]["task_definition"]["reopenings"]), 2)
        self.assertEqual(state["tasks"]["task_definition"]["status"], "verified")
        self.assertEqual(state["tasks"]["task_empirical"]["outcome"], "accepted_gap")
        self.assertEqual([row["task_id"] for row in state["noted_objections"].values()
                          if row.get("basis") == "reworks_spent"], ["task_definition"])
        self.assertEqual(len(drafts), 2)  # the first answer was given before this hook; one per rework

    def engine_state(self):
        return read_value(self.work / "question_research/state.json")


class RejectedReceiptTests(WorkflowCase):
    def setUp(self):
        super().setUp()
        self.searches = []

    def searching(self, responses):
        """Block the first reader step so the recovery searches the web; answer the searches in order."""
        def hook(prompt, schema, payload, kwargs):
            if schema is ResearchDecision and not self.searches:
                return decision("blocked")
            if schema is QuestionSearch:
                self.searches.append(prompt)
                return responses[min(len(self.searches), len(responses)) - 1]
        self.fixture.hook = hook

    def bad_search(self):
        candidate = fixtures.discovery(count=2).candidates[1].model_copy(update={"primary_source": False})
        return QuestionSearch(candidates=[candidate], limitations=["fixture"])

    def test_malformed_search_receipt_is_re_asked_with_the_rejection_named(self):
        self.searching([self.bad_search(), QuestionSearch(candidates=fixtures.discovery(count=2).candidates[1:], limitations=[])])
        self.fixture.download.side_effect = lambda url: (fixtures.HTML.replace(
            b"These sentences", b"Additional independent evidence. These sentences"), "text/html", url)
        engine = self.run_engine()
        self.assertEqual(engine.state["phase"], "completed")
        self.assertEqual(len(self.searches), 2)
        first_payload = self.searches[0].rsplit("\n", 1)[1]
        self.assertIn("Rejections:", self.searches[1])
        self.assertIn("Quellenauftrag", self.searches[1])
        self.assertTrue(self.searches[1].endswith("\n" + first_payload), "the JSON payload stays the last line")
        rejected = next((self.work / "question_research/tasks").glob("*/attempt_0/step_*/search_rejected_00.json"))
        self.assertEqual(json.loads(rejected.read_text(encoding="utf-8"))["code"], "invalid_model_output")
        self.assertTrue(rejected.with_name("search.json").exists())
        self.assertFalse(rejected.with_name("search_rejected_01.json").exists())

    def test_reader_payload_mismatch_is_re_asked_with_the_defect_named(self):
        readers = []

        def hook(prompt, schema, payload, kwargs):
            if schema is ResearchDecision:
                readers.append(prompt)
                if len(readers) == 1:
                    return decision("read")  # reads nothing: the payload contradicts the action
        self.fixture.hook = hook
        engine = self.run_engine()
        self.assertEqual(engine.state["phase"], "completed")
        self.assertEqual(len(readers), 2)
        self.assertIn("Rejections:", readers[1])
        self.assertIn("Action 'read' takes only 'windows'; supplied: none", readers[1])
        self.assertTrue(readers[1].endswith("\n" + readers[0].rsplit("\n", 1)[1]), "the JSON payload stays the last line")
        rejected = next((self.work / "question_research/tasks").glob("*/attempt_0/step_*/reader_rejected_00.json"))
        saved = json.loads(rejected.read_text(encoding="utf-8"))
        self.assertEqual((saved["code"], saved["value"]["action"]), ("invalid_model_output", "read"))
        self.assertTrue(rejected.with_name("reader.json").exists())

    def test_persistent_reader_payload_mismatch_blocks_after_named_retries(self):
        self.fixture.hook = lambda prompt, schema, payload, kwargs: (
            decision("answer", web_queries=["energy"]) if schema is ResearchDecision else None)
        with self.assertRaises(AppError) as caught:
            self.run_engine()
        # Spent corrections stop as a correction loop, not as an unreadable answer (research_patches.exhausted_code).
        self.assertEqual((caught.exception.code, caught.exception.status), ("rejected_output", "blocked"))
        self.assertIn("Action 'answer' takes only 'answer'; supplied: 'web_queries'", str(caught.exception))
        self.assertIn("wiederholt", str(caught.exception))
        self.assertEqual(self.calls(ResearchDecision), 3)

    def test_decision_schema_reports_a_payload_mismatch_instead_of_failing(self):
        window = {"reference": self.fixture.ref, "before": 0, "after": 1}
        search = {"query": "energy", "source_id": "", "offset": 0, "include_notes": False}
        self.assertIsNone(decision("blocked").payload_error())
        self.assertIsNone(decision("read", windows=[window]).payload_error())
        # A spare field beside the action's own is ignored (Asimov, 2026-09-30: a fifth of all reader calls
        # were asked again for one); the action's own field is still required, and blocking still takes none.
        self.assertIsNone(decision("read", windows=[window], searches=[search]).payload_error())
        self.assertIn("Action 'read' takes only 'windows'; supplied: 'searches'",
                      decision("read", searches=[search]).payload_error())
        self.assertIn("Action 'blocked' takes no payload; supplied: 'windows'",
                      decision("blocked", windows=[window]).payload_error())

    def test_a_fixable_answer_is_corrected_at_once_without_spending_a_step(self):
        # Asimov, 2026-09-30: the reader answered in its last step, a quote was cut, and the question blocked.
        prompts, cut = [], []

        def cut_quote(prompt, schema, payload, kwargs):
            if schema is not ResearchDecision:
                return None
            prompts.append(prompt)
            chosen = question_response(prompt, schema)
            if chosen is None or chosen.action != "answer" or cut:
                return None
            cut.append(chosen.model_copy(deep=True))
            cut[0].answer.findings[0].evidence[0].excerpt = "Models assign ... energy"
            return cut[0]
        self.fixture.hook = cut_quote
        row = self.run_engine().state["tasks"]["task_definition"]
        self.assertTrue(cut, "the fixture answered and its first answer was cut")
        self.assertEqual(row["status"], "verified")
        self.assertEqual([a["action"] for a in row["actions"]].count("answer"), 1, "the cut answer spent no step")
        self.assertEqual(self.calls(ResearchDecision), row["step"] + 1)
        self.assertIn("correct exactly these", prompts[-1])
        self.assertIn("It contains an ellipsis", prompts[-1])
        rejected = next((self.work / "question_research/tasks").glob("*/attempt_0/step_*/reader_rejected_00.json"))
        self.assertEqual(json.loads(rejected.read_text(encoding="utf-8"))["code"], "invalid_model_output")

    def fixture_review(self, payload):
        """The complete passing review of this fixture, as the parsed answer an adapter would validate."""
        review = AnswerReview(criteria=[dict(index=0, passed=True, reason="Supported by this fixture.")],
                              supported=True, source_adequacy=True, issues=[])
        return complete_fixture_response(review, payload).model_dump()

    def contract_violation(self, payload):
        """A review receipt that breaks a contract rule, reported exactly as the adapters report it."""
        review = self.fixture_review(payload)
        review["finding_support"][0].update(verdict="partially_supported", unsupported_clauses=[])
        try:
            AnswerReview.model_validate(review)
        except ValidationError as exc:
            return contract_rejection(exc, review, provider="Fixture")
        self.fail("the fixture review must violate the contract")

    def test_a_supported_verdict_with_named_clauses_is_a_limitation_not_a_rejection(self):
        def hook(prompt, schema, payload, kwargs):
            if schema is AnswerReview:
                review = self.fixture_review(payload)
                review["finding_support"][0]["unsupported_clauses"] = ["Year and publisher known only from metadata."]
                return AnswerReview.model_validate(review)
        self.fixture.hook = hook
        engine = self.run_engine()
        self.assertEqual(engine.state["phase"], "completed")
        self.assertEqual(self.calls(AnswerReview), 1)
        row = next(r for r in engine.state["tasks"].values() if r["status"] == "verified")
        self.assertEqual(row["verification"]["review"]["finding_support"][0]["verdict"], "partially_supported")
        self.assertIn("partial_support", [item["kind"] for item in row["verification"]["limitations"]])

    def test_a_contract_violation_reported_by_the_adapter_is_re_asked_with_the_defects_named(self):
        reviews = []

        def hook(prompt, schema, payload, kwargs):
            if schema is AnswerReview:
                reviews.append(prompt)
                if len(reviews) == 1:
                    raise self.contract_violation(payload)
        self.fixture.hook = hook
        engine = self.run_engine()
        self.assertEqual(engine.state["phase"], "completed")
        self.assertEqual(len(reviews), 2)
        self.assertIn("Rejections:", reviews[1])
        self.assertIn("Name the unsupported or contradicted clauses", reviews[1])
        self.assertTrue(reviews[1].endswith("\n" + reviews[0].rsplit("\n", 1)[1]), "the JSON payload stays the last line")
        rejected = next((self.work / "question_research/tasks").glob("*/attempt_0/review_*_rejected_00.json"))
        saved = json.loads(rejected.read_text(encoding="utf-8"))
        self.assertEqual(saved["code"], "rejected_output")
        self.assertEqual(saved["sha256"], digest(saved["value"]))
        self.assertEqual(saved["value"]["finding_support"][0]["verdict"], "partially_supported")
        self.assertTrue(rejected.with_name(rejected.name.replace("_rejected_00", "")).exists())

    def test_a_persistent_contract_violation_blocks_after_named_retries(self):
        def hook(prompt, schema, payload, kwargs):
            if schema is AnswerReview:
                raise self.contract_violation(payload)
        self.fixture.hook = hook
        with self.assertRaises(AppError) as caught:
            self.run_engine()
        self.assertEqual((caught.exception.code, caught.exception.status), ("rejected_output", "blocked"))
        self.assertIn("Name the unsupported or contradicted clauses", str(caught.exception))
        self.assertIn("wiederholt", str(caught.exception))
        self.assertEqual(self.calls(AnswerReview), 3)
        calls = len(self.fixture.calls)
        with self.assertRaises(AppError) as again:
            self.run_engine()
        self.assertEqual(again.exception.code, "rejected_output")
        self.assertEqual(len(self.fixture.calls), calls)

    def stuck_reader(self):
        """A reader payload that contradicts its action on every attempt: a defect no normalisation can settle
        (a search over its order is settled on its final attempt since 2026-10-02, so it no longer sticks)."""
        self.readers = []

        def hook(prompt, schema, payload, kwargs):
            if schema is ResearchDecision:
                self.readers.append(prompt)
                return decision("read")
        self.fixture.hook = hook

    def test_fresh_attempts_move_a_stuck_call_on_and_keep_its_rejections_readable(self):
        # Asimov and Ontologies, 2026-09-27: a routing call spent its three attempts; a resume replayed the
        # stop at once, and the only way on was a new research run.
        self.stuck_reader()
        with self.assertRaises(AppError):
            self.run_engine()
        write_yaml(self.work / "run_manifest.yaml", {**read_yaml(self.work / "run_manifest.yaml"), "status": "blocked"})
        stuck = stuck_calls(self.work)
        self.assertEqual(len(stuck), 1)
        folder, name = stuck[0]
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["approve", str(self.root), "--run-id", "run_test", "--fresh-attempts", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(output.getvalue())["fresh_attempts"]["calls"]), 1)
        self.assertEqual(sorted(p.name for p in folder.glob(f"{name}_superseded_*")),
                         [f"{name}_superseded_00_0{n}.json" for n in range(3)])
        self.assertEqual(stuck_calls(self.work), [])
        with self.assertRaises(AppError):
            approve_fresh_attempts(self.root, "run_test")  # nothing is stuck any more
        # The resume asks the model anew, and with a good answer the run goes on.
        before = len(self.readers)
        self.fixture.hook = lambda prompt, schema, payload, kwargs: self.readers.append(prompt) if schema is ResearchDecision else None
        engine = self.run_engine()
        self.assertEqual(engine.state["phase"], "completed")
        self.assertEqual(len(self.readers) - before, 1, "one fresh attempt, answered well")

    def test_exhausted_rejections_block_and_resume_makes_no_further_call(self):
        self.stuck_reader()
        with self.assertRaises(AppError) as caught:
            self.run_engine()
        self.assertEqual(caught.exception.code, "rejected_output")
        self.assertIn("wiederholt", str(caught.exception))
        self.assertEqual(len(self.readers), 3)
        calls = len(self.fixture.calls)
        with self.assertRaises(AppError) as again:
            self.run_engine()
        self.assertEqual(again.exception.code, "rejected_output")
        self.assertEqual(len(self.fixture.calls), calls)

    def test_a_search_over_its_order_keeps_its_first_candidates_on_the_final_attempt(self):
        # 2026-10-02: a search over its source order was refused three times, and every resume re-raised the
        # stop without a call. The final attempt keeps the first candidates, as the discovery does, and names the rest.
        self.fixture.config.research_limits.sources = 2  # one source read: this search may add one
        over = QuestionSearch(candidates=fixtures.discovery(count=3).candidates[1:], limitations=[])
        self.searching([over])
        self.fixture.download.side_effect = lambda url: (fixtures.HTML.replace(
            b"These sentences", b"Additional independent evidence. These sentences"), "text/html", url)
        engine = self.run_engine()
        self.assertEqual(engine.state["phase"], "completed")
        self.assertEqual(len(self.searches), 3)
        self.assertIn("Quellenauftrag", self.searches[2])
        receipt = next(r for r in engine.state["tasks"]["task_definition"]["search_receipts"] if r["lane"] == "web")
        kept, dropped = over.candidates
        self.assertEqual([c["url"] for c in receipt["candidates"]], [kept.url])
        self.assertTrue(any(dropped.title in text and "Quellenauftrag" in text for text in receipt["limitations"]))
        saved = next((self.work / "question_research/tasks").glob("*/attempt_0/step_*/search.json"))
        self.assertEqual(len(json.loads(saved.read_text(encoding="utf-8"))["value"]["candidates"]), 2,
                         "the receipt keeps the model's answer; only its use is settled")
        self.assertEqual(len(engine.index.sources), 2)

    def test_a_review_that_never_assesses_a_cited_source_is_settled_on_its_final_attempt(self):
        # Ontologies, 2026-10-01: t02's review was refused seven times for an unassessed source and the run
        # stopped twice. The refusal now names the source; the final attempt fills a conservative assessment.
        reviews = []

        def hook(prompt, schema, payload, kwargs):
            if schema is AnswerReview:
                reviews.append(prompt)
                review = AnswerReview.model_validate(self.fixture_review(payload))
                return review.model_copy(update={"source_assessments": []})
        self.fixture.hook = hook
        engine = self.run_engine()
        self.assertEqual(engine.state["phase"], "completed")
        self.assertEqual(len(reviews), 3)
        source = self.fixture.ref.split("#")[0]
        self.assertIn(f"Assess the suitability and identity of every cited source exactly once. Missing: {source}.",
                      reviews[1])
        row = engine.state["tasks"]["task_definition"]
        assessment = row["verification"]["review"]["source_assessments"][0]
        self.assertEqual((assessment["source_id"], assessment["independence"], assessment["roles"]),
                         (source, "unknown", ["unknown"]))
        self.assertIn("review_normalised", [item["kind"] for item in row["verification"]["limitations"]])

    @composed_generation()
    def test_saved_receipt_that_fails_todays_check_is_retired_and_re_asked(self):
        self.run_engine()
        path = self.work / "question_research/synthesis/audit_00/assessment.json"
        saved = json.loads(path.read_text(encoding="utf-8"))
        saved["value"]["requirements"][0]["finding_ids"] = ["f_unknown"]
        saved["sha256"] = digest(saved["value"])
        write_json(path, saved)
        assessments = self.calls(ResearchAssessment)
        again = self.run_engine()
        self.assertEqual(again.state["phase"], "completed")
        self.assertEqual(self.calls(ResearchAssessment), assessments + 1)
        self.assertTrue(path.with_name("assessment_rejected_00.json").exists())
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["value"]["requirements"][0]["finding_ids"], ["f_energy"])

    def test_plan_beyond_the_affordable_task_count_is_re_asked_then_accepted(self):
        # Nothing spent yet and the default of 16 calls per task (no calibration history in a fresh project):
        # affordable = (20 - 0 - 4) // 16 = 1 task, so a three-task plan still exceeds the allowance.
        self.fixture.config.research_limits.model_calls = 20
        plans = []

        def oversized(prompt, schema, payload, kwargs):
            if schema is QuestionPlan:
                plans.append(json.loads(prompt.splitlines()[-1]))
                return QuestionPlan(tasks=[task_value(f"task_{n}") for n in range(3)])
        self.fixture.hook = oversized
        engine = self.engine()
        engine.initialise(self.fixture.discovery, self.fixture.index, None, [])
        self.assertEqual(len(plans), 3)
        self.assertEqual((plans[0]["planning_budget"]["max_tasks"], plans[0]["planning_budget"]["expected_calls_per_task"]), (1, 16))
        self.assertEqual(plans[0]["planning_budget"]["expected_calls_source"], "default")
        self.assertNotIn("Rejections:", plans[0].get("brief", {}).get("topic", ""))
        rejected = json.loads((self.work / "question_research/plan_rejected_01.json").read_text(encoding="utf-8"))
        self.assertEqual(rejected["code"], "plan_exceeds_allowance")
        self.assertEqual(len(engine.state["plan"]["tasks"]), 3, "the final attempt keeps the plan and lets the projection decide")
        # The scope reviewer may not be blamed for a plan it cannot shrink.
        self.assertEqual(sum(c[0].__name__ == "QuestionScopeReview" for c in self.fixture.calls), 1)


class StateGrowthTests(WorkflowCase):
    def test_receipts_and_index_copies_stay_small_and_reload_exactly(self):
        decisions = []

        def recover(prompt, schema, payload, kwargs):
            if schema is ResearchDecision:
                decisions.append(1)
                if len(decisions) == 1:
                    return decision("blocked")
            if schema is QuestionSearch:
                return QuestionSearch(candidates=fixtures.discovery(count=2).candidates[1:], limitations=[])
        self.fixture.hook = recover
        self.fixture.download.side_effect = lambda url: (fixtures.HTML.replace(
            b"These sentences", b"Additional independent evidence. These sentences"), "text/html", url)
        engine = self.run_engine()
        self.assertEqual(len(engine.index.sources), 2)
        receipts = engine.state["tasks"]["task_definition"]["search_receipts"]
        local = [r for r in receipts if r["lane"] == "local"]
        self.assertTrue(local)
        self.assertTrue(all("result" not in r and r["candidate_refs"] for r in local))
        manifests = sorted((self.work / "question_research/indexes").glob("*.json"))
        self.assertEqual(len(manifests), 2)
        for path in manifests:
            text = path.read_text(encoding="utf-8")
            self.assertIn("index_manifest.v1", text)
            self.assertNotIn("Models assign an energy", text)
            self.assertEqual(digest(load_index(self.root, path).model_dump()), path.stem)
        legacy = self.work / "question_research/indexes/legacy.json"
        save_value(legacy, engine.index.model_dump())
        self.assertEqual(load_index(self.root, legacy), engine.index)
        receipt = next((self.work / "question_research/tasks").glob("*/attempt_0/step_*/downloads.json"))
        saved = read_value(receipt)
        self.assertNotIn("index", saved)
        self.assertEqual(len(saved["added"]), 1)
        self.assertEqual(saved["base"], manifests[0].stem if digest(self.fixture.index.model_dump()) == manifests[0].stem else manifests[1].stem)
        public = json.loads((self.work / "research_questions.json").read_text(encoding="utf-8"))
        self.assertNotIn("search_receipts", public["questions"][0])
        self.assertGreater(public["questions"][0]["search_count"], 0)


class BudgetRefundTests(unittest.TestCase):
    def test_unfinished_calls_of_a_stopped_worker_are_refunded_once(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp) / "runs/run_x"
            write_json(work / "budget.json", {"model_calls": 3, "search_rounds": 1, "sequence": 3})
            write_json(work / "calls/call_001/response.json", {"ok": True})
            write_json(work / "calls/call_002/output_schema.json", {"title": "X"})
            write_json(work / "calls/call_002/failure.json", {"code": "invalid_model_output"})
            write_json(work / "calls/call_003/activity.json", {"status": "running"})
            write_json(work / "calls/call_003/provider_choice.json", {"provider": "codex_cli", "search": True})
            self.assertEqual(reconcile_budget(work), [3])
            budget = json.loads((work / "budget.json").read_text(encoding="utf-8"))
            self.assertEqual((budget["model_calls"], budget["search_rounds"], budget["refunded"]), (2, 0, [3]))
            self.assertEqual(reconcile_budget(work), [])
            # The next reservation never reuses a refunded directory number.
            self.assertEqual(reserve_call(work, ResearchLimits(model_calls=10)), 4)
            self.assertEqual(json.loads((work / "budget.json").read_text(encoding="utf-8"))["model_calls"], 3)

    def test_a_spent_limit_names_itself_and_charges_nothing(self):
        # D-152: the Studio told the two stops apart by "Rechercherunden" in the German message.
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp) / "runs/run_x"
            write_json(work / "budget.json", {"model_calls": 2, "search_rounds": 1, "sequence": 2})
            for limits, search, limit in ((ResearchLimits(model_calls=5, search_rounds=1), True, "search_rounds"),
                                          (ResearchLimits(model_calls=2, search_rounds=1), True, "model_calls"),
                                          (ResearchLimits(model_calls=2, search_rounds=4), False, "model_calls")):
                with self.subTest(limit=limit, search=search, calls=limits.model_calls):
                    with self.assertRaises(AppError) as spent:
                        reserve_call(work, limits, search=search)
                    self.assertEqual((spent.exception.code, spent.exception.status, spent.exception.details),
                                     ("research_budget_exhausted", "blocked", {"limit": limit}))
            self.assertEqual(json.loads((work / "budget.json").read_text(encoding="utf-8")),
                             {"model_calls": 2, "search_rounds": 1, "sequence": 2})
            # A call without search still has room when only the search rounds are spent.
            self.assertEqual(reserve_call(work, ResearchLimits(model_calls=5, search_rounds=1)), 3)


def text_pdf(text, title=None):
    """A one-page PDF whose text layer holds ``text``, built like the fixture in test_research."""
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    stream = DecodedStreamObject()
    stream.set_data(("BT /F1 12 Tf 30 700 Td (" + text + ") Tj ET").encode())
    page[NameObject("/Contents")] = stream
    if title:
        writer.add_metadata({"/Title": title})
    return writer


PAGE_TEXT = ("Models assign an energy to each configuration and lower energy means compatibility in this synthetic "
             "test page. Learning and inference are distinct operations. These sentences are test material only, "
             "long enough to count as a readable page of text for the importer.")


class SourceIsolationTests(unittest.TestCase):
    def test_pdf_parsing_that_exceeds_its_wall_clock_is_one_unreadable_source(self):
        with patch("podcast_automate.sources.subprocess.run", side_effect=subprocess.TimeoutExpired("pdf", 1)):
            with self.assertRaises(AppError) as caught:
                extract(b"%PDF-1.4 crafted", "application/pdf", "paper.pdf")
        self.assertEqual(caught.exception.code, "source_unreadable")
        self.assertIn("Sekunden", str(caught.exception))
        with patch("podcast_automate.sources.subprocess.run", return_value=Mock(returncode=2, stdout=b'{"error":"X"}')):
            with self.assertRaises(AppError):
                extract(b"%PDF-1.4 crafted", "application/pdf", "paper.pdf")

    def test_pdf_failures_name_their_cause(self):
        """A dropped PDF says which reader limit or parser error dropped it; a raw class name is the floor."""
        cases = [(b'{"error":"UnreadablePdf","reason":"encrypted"}', "source_unreadable", "verschl", {"pdf_reason": "encrypted"}),
                 (b'{"error":"UnreadablePdf","reason":"too_many_pages"}', "source_too_large", "300 Seiten", {"pdf_reason": "too_many_pages"}),
                 (b'{"error":"UnreadablePdf","reason":"text_too_large"}', "source_too_large", "1 MiB", {"pdf_reason": "text_too_large"}),
                 (b'{"error":"PdfReadError"}', "source_unreadable", "(PdfReadError)", {"parser_error": "PdfReadError"}),
                 (b'{"error":"not a class name; <script>"}', "source_unreadable", "eingelesen werden.", {}),
                 (b"garbage", "source_unreadable", "eingelesen werden.", {})]
        for stdout, code, phrase, details in cases:
            with self.subTest(stdout=stdout),                     patch("podcast_automate.sources.subprocess.run", return_value=Mock(returncode=2, stdout=stdout)):
                with self.assertRaises(AppError) as caught:
                    extract(b"%PDF-1.4 crafted", "application/pdf", "paper.pdf")
            self.assertEqual(caught.exception.code, code)
            self.assertIn(phrase, str(caught.exception))
            self.assertEqual(caught.exception.details, details)
            self.assertNotIn("<script>", str(caught.exception))

    def test_image_only_pdf_names_its_missing_text_layer(self):
        """A scan reports its page count and how many pages carry text, instead of guessing at a login wall."""
        verdict = {"metadata": {"extraction_coverage": {"pages_total": 3, "pages_with_text": 0, "empty_pages": [1, 2, 3]}},
                   "blocks": [["", 1], ["", 2], ["", 3]]}
        with patch("podcast_automate.sources.subprocess.run",
                   return_value=Mock(returncode=0, stdout=json.dumps(verdict).encode("utf-8"))):
            with self.assertRaises(AppError) as caught:
                extract(b"%PDF-1.4 scanned", "application/pdf", "scan.pdf")
        self.assertEqual(caught.exception.code, "source_unreadable")
        self.assertIn("0 von 3 Seiten", str(caught.exception))
        self.assertIn("OCR", str(caught.exception))
        self.assertEqual(caught.exception.details, {"pages_total": 3, "pages_with_text": 0})
        # Too little text without page coverage keeps the generic wording.
        with patch("podcast_automate.sources.subprocess.run",
                   return_value=Mock(returncode=0, stdout=json.dumps({"metadata": {}, "blocks": [["", 1]]}).encode("utf-8"))):
            with self.assertRaises(AppError) as caught:
                extract(b"%PDF-1.4 empty", "application/pdf", "empty.pdf")
        self.assertEqual(caught.exception.details, {})

    def test_pdf_reader_reports_its_limits_by_token(self):
        """The real child process names an encrypted file, so the parent's wording is not a guess."""
        from pypdf import PdfWriter
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.encrypt("owner", "user")
        buffer = io.BytesIO()
        writer.write(buffer)
        with self.assertRaises(AppError) as caught:
            extract(buffer.getvalue(), "application/pdf", "locked.pdf")
        self.assertEqual(caught.exception.code, "source_unreadable")
        self.assertEqual(caught.exception.details, {"pdf_reason": "encrypted"})

    def test_a_pdf_that_takes_too_much_memory_ends_its_reader_by_name(self):
        """The real child process stops itself at its memory limit; a small crafted PDF took gigabytes (D-289)."""
        from pypdf import PdfWriter
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        buffer = io.BytesIO()
        writer.write(buffer)
        start = "import sys; from podcast_automate import pdf_text; {}sys.exit(pdf_text.main())"
        for lowered, code in (("", 0), ("pdf_text.MAX_MEMORY = 1; ", 2)):
            with self.subTest(limit=lowered):
                child = subprocess.run([sys.executable, "-c", start.format(lowered)], input=buffer.getvalue(),
                                       capture_output=True, timeout=60)
                self.assertEqual(child.returncode, code, child.stderr)
        for book in (False, True):
            refused = pdf_failure(child.stdout, book=book)
            self.assertEqual((refused.code, refused.details), ("source_too_large", {"pdf_reason": "too_much_memory"}))
            self.assertIn("2 GB", str(refused))

    def test_http_failures_report_their_status_code(self):
        with patch("podcast_automate.sources.public_url", side_effect=lambda url: url),                 patch("podcast_automate.sources.urllib.request.build_opener") as build:
            build.return_value.open.side_effect = urllib.error.HTTPError("https://example.org/p.pdf", 403, "Forbidden", {}, io.BytesIO(b"secret body"))
            with self.assertRaises(AppError) as caught:
                download("https://example.org/p.pdf")
            self.assertEqual((caught.exception.code, caught.exception.details), ("source_download_failed", {"http_status": 403}))
            self.assertIn("HTTP 403", str(caught.exception))
            self.assertNotIn("secret body", str(caught.exception))
            build.return_value.open.side_effect = urllib.error.URLError("unreachable")
            with self.assertRaises(AppError) as caught:
                download("https://example.org/p.pdf")
            self.assertIn("(URLError)", str(caught.exception))

    def test_failure_rows_carry_a_selectable_code(self):
        row = import_failure("https://example.org/a.pdf", AppError("PDF ist verschlüsselt.", code="source_unreadable"))
        self.assertEqual(row, {"source": "https://example.org/a.pdf", "reason": "PDF ist verschlüsselt.", "code": "source_unreadable"})
        self.assertEqual(import_failure("x", OSError("disk"))["code"], "import_failed")

    def test_child_output_survives_a_narrow_console_encoding(self):
        """Ligatures or symbols in a parsed PDF used to crash the child on a cp1252 pipe (Windows) after a
        successful parse, and the parent saw only a generic failure."""
        writer = text_pdf(PAGE_TEXT, title="Résumé ∑ ﬁ")
        buffer = io.BytesIO()
        writer.write(buffer)
        with patch.dict(os.environ, {"PYTHONIOENCODING": "ascii"}):
            kind, _, metadata, sections = extract(buffer.getvalue(), "application/pdf", "ligatures.pdf")
        self.assertEqual((kind, metadata["title"]), ("pdf", "Résumé ∑ ﬁ"))
        self.assertIn("Models assign an energy", sections[0].text)
        self.assertEqual(metadata["extraction_coverage"]["pages_with_text"], 1)

    def test_owner_locked_pdf_opens_with_the_empty_user_password(self):
        """Copy and print restrictions alone do not make a public document unreadable, whatever the cipher. pypdf's
        default is RC4; Acrobat locks with AES-128 or AES-256, which pypdf reads only with a crypto backend (the
        package's pypdf[crypto] dependency, 2026-11-14 review: without it every AES-locked source was "encrypted")."""
        for algorithm in (None, "AES-128", "AES-256"):
            with self.subTest(algorithm=algorithm or "RC4-128 (pypdf's default)"):
                writer = text_pdf(PAGE_TEXT)
                writer.encrypt(user_password="", owner_password="owner", algorithm=algorithm)
                buffer = io.BytesIO()
                writer.write(buffer)
                kind, _, _, sections = extract(buffer.getvalue(), "application/pdf", "restricted.pdf")
                self.assertEqual(kind, "pdf")
                self.assertIn("Models assign an energy", sections[0].text)

    def test_a_real_user_password_stays_unreadable_with_every_cipher(self):
        for algorithm in ("AES-128", "AES-256"):
            with self.subTest(algorithm=algorithm):
                writer = text_pdf(PAGE_TEXT)
                writer.encrypt(user_password="user", owner_password="owner", algorithm=algorithm)
                buffer = io.BytesIO()
                writer.write(buffer)
                with self.assertRaises(AppError) as caught:
                    extract(buffer.getvalue(), "application/pdf", "locked.pdf")
                self.assertEqual((caught.exception.code, caught.exception.details),
                                 ("source_unreadable", {"pdf_reason": "encrypted"}))

    def test_name_resolution_cannot_hang_the_worker(self):
        def slow(*args, **kwargs):
            time.sleep(0.5)
            return []
        with patch("podcast_automate.sources.DNS_TIMEOUT_SECONDS", 0.05), \
                patch("podcast_automate.sources.socket.getaddrinfo", side_effect=slow):
            with self.assertRaises(AppError) as caught:
                public_url("https://example.org/paper")
        self.assertEqual(caught.exception.code, "source_download_failed")
        self.assertIn("DNS-Zeitlimit", str(caught.exception))


class StallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        script = self.root / "server.py"
        script.write_text(SERVER, encoding="utf-8")
        self.adapter = CodexAdapter(RuntimeSettings(codex_model="gpt-6-astra", text_timeout_seconds=8), reasoning_effort="xhigh")
        mock = patch.object(self.adapter, "command", return_value=[sys.executable, str(script)])
        mock.start()
        self.addCleanup(mock.stop)

    def test_silent_stream_is_stopped_as_a_stall_well_before_the_deadline(self):
        with patch("podcast_automate.codex.STALL_TIMEOUT_SECONDS", 1), patch.dict(os.environ, {"PLA_STREAM_TEST": "hang"}):
            started = time.monotonic()
            with self.assertRaises(AppError) as caught:
                self.adapter.structured("Synthetic test only", Result, self.root / "call", prompt_version="test")
        self.assertEqual(caught.exception.code, "stall")
        self.assertLess(time.monotonic() - started, 6)
        failure = json.loads((self.root / "call/failure.json").read_text(encoding="utf-8"))
        self.assertEqual((failure["code"], failure["stall_timeout_seconds"]), ("stall", 1))
        self.assertFalse((self.root / "call/response.json").exists())

    def test_pool_repeats_a_stalled_call_once_then_reports_it(self):
        pool = AdapterPool(RuntimeSettings(codex_model="gpt-6-astra"),
                           {"provider": "codex_cli", "model": "gpt-6-astra", "reasoning_effort": None})
        outcomes = [AppError("hung", code="stall"),
                    (TextProbeOutput(topic="t", focus_questions=["q"], note="n"), {"provider": "codex_cli"})]

        def fake(prompt, output_type, directory, **kwargs):
            value = outcomes.pop(0)
            if isinstance(value, Exception):
                raise value
            return value
        directory = self.root / "pooled"
        with patch("podcast_automate.codex.CodexAdapter.structured", side_effect=fake):
            output, _ = pool.structured("Synthetic", TextProbeOutput, directory, prompt_version="test")
        self.assertEqual(output.topic, "t")
        self.assertEqual(json.loads((directory / "stall_retry.json").read_text(encoding="utf-8"))["provider"], "codex_cli")
        with patch("podcast_automate.codex.CodexAdapter.structured", side_effect=AppError("hung", code="stall")):
            with self.assertRaises(AppError) as caught:
                pool.structured("Synthetic", TextProbeOutput, self.root / "twice", prompt_version="test")
        self.assertEqual(caught.exception.code, "stall")

    def test_pool_repeats_an_answer_claude_could_not_shape_once_then_reports_it(self):
        pool = AdapterPool(RuntimeSettings(), {"provider": "claude_code", "model": "claude-sonnet-5-5", "reasoning_effort": "high"})
        outcomes = [AppError("shape", code="claude_structured_output"),
                    (TextProbeOutput(topic="t", focus_questions=["q"], note="n"), {"provider": "claude_code"})]

        def fake(prompt, output_type, directory, **kwargs):
            value = outcomes.pop(0)
            if isinstance(value, Exception):
                raise value
            return value
        directory = self.root / "pooled"
        with patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", side_effect=fake),              patch("podcast_automate.provider_pool.subscriptions.record_claude_success"):
            output, _ = pool.structured("Synthetic", TextProbeOutput, directory, prompt_version="test")
        self.assertEqual(output.topic, "t")
        self.assertEqual(json.loads((directory / "format_retry.json").read_text(encoding="utf-8"))["provider"], "claude_code")
        with patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured",
                   side_effect=AppError("shape", code="claude_structured_output")):
            with self.assertRaises(AppError) as caught:
                pool.structured("Synthetic", TextProbeOutput, self.root / "twice", prompt_version="test")
        self.assertEqual(caught.exception.code, "claude_structured_output")


class PromptSizeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_oversized_prompt_never_starts_claude_and_auto_mode_routes_around_it(self):
        adapter = ClaudeCodeAdapter(RuntimeSettings(), model="claude-opus-5", reasoning_effort="high")
        with patch("podcast_automate.claude_code.PROMPT_LIMIT_CHARS", 10), \
                patch.object(ClaudeCodeAdapter, "check_login", side_effect=AssertionError("must not start")):
            with self.assertRaises(AppError) as caught:
                adapter.structured("x" * 11, TextProbeOutput, self.root / "call", prompt_version="test")
        self.assertEqual((caught.exception.code, caught.exception.status), ("prompt_too_large", "blocked"))
        fakes = QuotaFakes(self, codex=False)
        pool = AdapterPool(RuntimeSettings(), {"provider": "auto", "prefer": "codex_cli", "candidates": auto_candidates()})
        with patch("podcast_automate.provider_pool.prompt_limit", return_value=10), \
                patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured", side_effect=AssertionError("excluded")):
            with self.assertRaises(AppError) as paused:
                pool.structured("x" * 11, TextProbeOutput, self.root / "auto", prompt_version="test")
            self.assertEqual(paused.exception.status, "waiting_for_quota")
            self.assertEqual(json.loads((self.root / "auto/prompt_size.json").read_text(encoding="utf-8"))["excluded"], ["claude_code"])
            fakes.codex = True
            with patch("podcast_automate.codex.CodexAdapter.structured",
                       return_value=(TextProbeOutput(topic="t", focus_questions=["q"], note="n"), {"provider": "codex_cli"})):
                output, _ = pool.structured("x" * 11, TextProbeOutput, self.root / "auto", prompt_version="test")
        self.assertEqual(output.topic, "t")
        self.assertEqual(json.loads((self.root / "auto/provider_choice.json").read_text(encoding="utf-8"))["provider"], "codex_cli")

    def test_opus_5_5_takes_the_prompts_its_window_holds_and_opus_5_refuses_them(self):
        # The 330 407-character audit part the Asimov run stopped on: Opus 5.5 has a native
        # 1 000 000-token window (CLI 2.1.283), Opus 5 keeps the 200 000-token calibration.
        prompt = "x" * 330_407
        self.assertEqual((prompt_limit("claude-opus-5"), prompt_limit("claude-opus-5-5")), (300_000, 1_500_000))
        started = AppError("login reached", code="started")
        for model, code in (("claude-opus-5", "prompt_too_large"), ("claude-opus-5-5", "started")):
            adapter = ClaudeCodeAdapter(RuntimeSettings(), model=model, reasoning_effort="high")
            with self.subTest(model=model), patch.object(ClaudeCodeAdapter, "check_login", side_effect=started):
                with self.assertRaises(AppError) as caught:
                    adapter.structured(prompt, TextProbeOutput, self.root / model, prompt_version="test")
                self.assertEqual(caught.exception.code, code)
        QuotaFakes(self, codex=False)
        pool = AdapterPool(RuntimeSettings(), {"provider": "auto", "prefer": "claude_code", "candidates": auto_candidates()})
        with patch("podcast_automate.claude_code.ClaudeCodeAdapter.structured",
                   return_value=(TextProbeOutput(topic="t", focus_questions=["q"], note="n"), {"provider": "claude_code"})):
            pool.structured(prompt, TextProbeOutput, self.root / "auto", prompt_version="test")
        self.assertFalse((self.root / "auto/prompt_size.json").exists())
        self.assertEqual(json.loads((self.root / "auto/provider_choice.json").read_text(encoding="utf-8"))["provider"], "claude_code")


class StudioApprovalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name)
        self.root = self.workspace / "projects" / "example"
        init_project(self.root, TopicBrief(topic="A test project", voice_profile={"host_a": "Aiden", "host_b": "Vivian"}))
        self.server = make_server(self.workspace, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.app = self.server.studio
        self.work = self.root / "runs/run_x"
        write_yaml(self.work / "run_manifest.yaml", RunManifest(run_id="run_x", kind="research", project_hash="0" * 64,
                                                                input_hash="b" * 64, stages={}).model_dump(mode="json"))
        save_value(self.work / "question_research/state.json",
                   {"tasks": {"task_a": {"status": "blocked"}, "task_b": {"status": "pending"},
                              "task_c": {"status": "blocked"}}})

    def request(self, path, data=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        base = {"X-Studio-Token": self.app.token, "Content-Type": "application/json"}
        base.update(headers or {})
        connection.request("GET" if data is None else "POST", path,
                           None if data is None else json.dumps(data), headers=base)
        response = connection.getresponse()
        body = response.read()
        connection.close()
        return response.status, body

    def test_every_dispute_of_the_round_can_be_decided_before_the_resume(self):
        # Ontologies, 2026-09-27: three disputes in one round meant three stops, one per decision.
        objections = {oid: {"id": oid, "task_id": "task_a", "reason": f"Reason {oid}", "correction": "c",
                            "closure_condition": "k"} for oid in ("obj_a", "obj_b")}
        save_value(self.work / "question_research/state.json", {"audit_round": 1, "objections": objections, "tasks": {}})
        folder = self.work / "question_research/synthesis/audit_01"
        checks = [{"objection_id": oid, "verdict": "review_disagreement", "references": [], "reason": f"Reviewer {oid}"}
                  for oid in ("obj_a", "obj_b")]
        write_json(folder / "grounding_0_merged.json", {"parts": 2, "review": {"issues": [], "objection_checks": checks}})
        save_value(folder / "review_disagreement.json", {**checks[0], "objection": objections["obj_a"]})
        questions = {"audit_round": 1, "questions": [{"id": "task_a", "question": "Frage A"}]}
        shown = disputed_objections(self.work, {"input_hash": "b" * 64}, questions)
        self.assertEqual([(row["objection_id"], row["objection"]["reason"]) for row in shown],
                         [("obj_a", "Reason obj_a"), ("obj_b", "Reason obj_b")])
        for oid in ("obj_b", "obj_a"):  # the second before the first: any order before the resume
            self.assertEqual(self.request("/api/projects/example/approve",
                                          {"kind": "dispute", "run_id": "run_x", "objection_id": oid, "decision": "reviewer"})[0], 200)
        self.assertEqual(sorted(dispute_decisions(self.work, "b" * 64)), ["obj_a", "obj_b"])
        self.assertEqual([row["decision"]["decision"] for row in disputed_objections(self.work, {"input_hash": "b" * 64}, questions)],
                         ["reviewer", "reviewer"])

    def test_finishing_with_residual_objections_needs_an_audited_unfinished_run(self):
        request = {"kind": "residual", "run_id": "run_x", "note": "Reicht für die Folge."}
        for state in ({"audit_round": 0, "phase": "questions", "tasks": {}},       # nothing audited yet
                      {"audit_round": 2, "phase": "completed", "tasks": {}}):      # already finished
            save_value(self.work / "question_research/state.json", state)
            with self.subTest(state=state):
                self.assertEqual(self.request("/api/projects/example/approve", request)[0], 400)
        self.assertIsNone(residual_finish(self.work, "b" * 64))
        save_value(self.work / "question_research/state.json", {"audit_round": 2, "phase": "questions", "tasks": {}})
        self.assertEqual(self.request("/api/projects/example/approve", request)[0], 200)
        self.assertEqual(residual_finish(self.work, "b" * 64)["note"], "Reicht für die Folge.")
        # Asking again keeps the first request.
        self.assertEqual(self.request("/api/projects/example/approve", {**request, "note": "anders"})[0], 200)
        self.assertEqual(residual_finish(self.work, "b" * 64)["note"], "Reicht für die Folge.")

    def test_a_disputed_objection_is_decided_only_while_the_run_stops_on_it(self):
        objection = {"id": "obj_a", "task_id": "task_a", "reason": "The scope is not in the passage.",
                     "correction": "Remove the scope.", "closure_condition": "No scope claim remains."}
        save_value(self.work / "question_research/state.json",
                   {"audit_round": 1, "objections": {"obj_a": objection}, "tasks": {"task_a": {"status": "verified"}}})
        request = {"kind": "dispute", "run_id": "run_x", "objection_id": "obj_a", "decision": "reviewer", "note": "Trägt."}
        self.assertEqual(self.request("/api/projects/example/approve", request)[0], 400, "the run did not stop on it")
        save_value(self.work / "question_research/synthesis/audit_01/review_disagreement.json",
                   {"objection_id": "obj_a", "verdict": "review_disagreement", "references": ["src#s1"],
                    "reason": "The passage now carries the scope.", "objection": objection})
        for wrong in ({"objection_id": "obj_b"}, {"decision": "maybe"}):
            with self.subTest(wrong=wrong):
                self.assertEqual(self.request("/api/projects/example/approve", {**request, **wrong})[0], 400)
        questions = {"audit_round": 1, "questions": [{"id": "task_a", "question": "Frage A"}]}
        shown = disputed_objection(self.work, {"input_hash": "b" * 64}, questions)
        self.assertEqual((shown["question"], shown["objection"]["correction"], shown["review"]["reason"], shown["decision"]),
                         ("Frage A", "Remove the scope.", "The passage now carries the scope.", None))
        self.assertEqual(self.request("/api/projects/example/approve", request)[0], 200)
        self.assertEqual(dispute_decisions(self.work, "b" * 64)["obj_a"]["note"], "Trägt.")
        # Changing sides before the resume replaces the decision.
        self.assertEqual(self.request("/api/projects/example/approve", {**request, "decision": "objection"})[0], 200)
        self.assertEqual({k: v["decision"] for k, v in dispute_decisions(self.work, "b" * 64).items()}, {"obj_a": "objection"})
        self.assertEqual(disputed_objection(self.work, {"input_hash": "b" * 64}, questions)["decision"]["decision"], "objection")

    def test_an_access_gap_names_a_criterion_and_a_source_this_run_could_not_read(self):
        index_hash = "c" * 64
        save_value(self.work / "question_research/state.json",
                   {"plan": {"tasks": [{"id": "task_c", "acceptance": ["Reports the benchmark", "Verifies the figures"]}]},
                    "tasks": {"task_c": {"status": "blocked"}}, "index_hash": index_hash})
        save_value(self.work / "question_research/indexes" / f"{index_hash}.json", {"schema_version": "1.0", "sources": [], "failures": [
            {"source": "https://publisher.example/chapter", "reason": "Quellenabruf fehlgeschlagen (HTTP 403).",
             "code": "source_download_failed"}]})
        request = {"kind": "access_gap", "run_id": "run_x", "task_id": "task_c", "criterion": 1,
                   "source": "https://publisher.example/chapter"}
        for wrong in ({"source": "https://elsewhere.example/"}, {"criterion": "1"}, {"criterion": 2}):
            with self.subTest(wrong=wrong):
                self.assertEqual(self.request("/api/projects/example/approve", {**request, **wrong})[0], 400)
        status, body = self.request("/api/projects/example/approve", request)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["access_gap"]["evidence"], "Quellenabruf fehlgeschlagen (HTTP 403).")
        self.assertEqual([(g["task_id"], g["criterion"]) for g in criterion_gaps(self.work, "b" * 64)], [("task_c", 1)])

    def test_approvals_are_explicit_actions_bound_to_the_run(self):
        status, _ = self.request("/api/projects/example/approve",
                                 {"kind": "gap", "run_id": "run_x", "task_id": "task_a", "reason": "ok"})
        self.assertEqual(status, 200)
        self.assertEqual(list(accepted_gaps(self.work, "b" * 64)), ["task_a"])
        self.assertEqual(self.request("/api/projects/example/approve",
                                      {"kind": "gap", "run_id": "run_x", "task_id": "task_b"})[0], 400)
        status, _ = self.request("/api/projects/example/approve",
                                 {"kind": "retry", "run_id": "run_x", "task_id": "task_c", "hint": "Originalquelle lesen"})
        self.assertEqual(status, 200)
        self.assertEqual(retry_requests(self.work, "b" * 64)["task_c"]["hint"], "Originalquelle lesen")
        # A pending task and an accepted gap are never retried.
        self.assertEqual(self.request("/api/projects/example/approve",
                                      {"kind": "retry", "run_id": "run_x", "task_id": "task_b"})[0], 400)
        self.assertEqual(self.request("/api/projects/example/approve",
                                      {"kind": "retry", "run_id": "run_x", "task_id": "task_a"})[0], 400)
        status, _ = self.request("/api/projects/example/approve",
                                 {"kind": "model_calls", "run_id": "run_x", "model_calls": 800, "search_rounds": 60})
        self.assertEqual(status, 200)
        status, _ = self.request("/api/projects/example/approve", {"kind": "model_calls", "run_id": "run_x", "sources": 190})
        self.assertEqual(status, 200)
        limits = effective_limits(self.work, TopicBrief(topic="x").research_limits, "b" * 64)
        self.assertEqual((limits.model_calls, limits.search_rounds, limits.sources), (800, 60, 190))
        self.assertEqual(self.request("/api/projects/example/approve",
                                      {"kind": "model_calls", "run_id": "run_x", "model_calls": 100})[0], 400)
        self.assertEqual(self.request("/api/projects/example/approve",
                                      {"kind": "gap", "run_id": "run_x", "task_id": "task_a"},
                                      {"X-Studio-Token": "wrong"})[0], 403)

    def test_paused_job_is_resumed_automatically_after_its_named_reset(self):
        past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        job = {"id": "j1", "action": "research", "status": "waiting_for_quota", "started_at": now(), "retry_at": past,
               "run": {"run_id": "run_x", "kind": "research", "status": "waiting_for_quota", "stages": {}}}
        write_json(self.root / "studio/job.json", job)
        self.assertEqual(self.app.due_resumes(), [("example", "run_x", 0)])
        self.assertEqual(self.app.job(self.root)["auto_resume_at"], past)
        write_json(self.root / "studio/job.json", {**job, "retry_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()})
        self.assertEqual(self.app.due_resumes(), [])
        write_json(self.root / "studio/job.json", {**job, "auto_resume_count": 3})
        self.assertEqual(self.app.due_resumes(), [])
        self.assertNotIn("auto_resume_at", self.app.job(self.root))
        write_json(self.root / "studio/job.json", job)
        captured = []

        class Pipe(io.StringIO):
            def close(self):
                captured.append(self.getvalue())
                super().close()
        process = Mock(stdin=Pipe())
        process.poll.return_value = None
        with patch("podcast_automate.studio.subprocess.Popen", return_value=process):
            self.assertEqual(self.app.resume_due(), ["example"])
        payload = json.loads(captured[0])
        self.assertEqual((payload["action"], payload["run_id"]), ("resume", "run_x"))
        # The count lives in the job record the worker carries through, so a paused chain stays bounded.
        resumed = read_json(self.root / "studio/job.json")
        self.assertEqual((resumed["status"], resumed["auto_resume_count"]), ("running", 1))


if __name__ == "__main__":
    unittest.main()
