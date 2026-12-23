import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from podcast_automate.errors import AppError
from podcast_automate.research import run_research, source_context
from podcast_automate.evidence_models import SynthesisRelation
from podcast_automate.research_evidence import user_notes
from podcast_automate.research_models import Evidence, Finding, ResearchDossier, SourceSection
from podcast_automate.research_quality import ResearchAssessment, partly_supported, quality_report, requirements_for
from podcast_automate.runner import outputs_valid
from podcast_automate.scripting import load_research
from podcast_automate.storage import read_yaml, write_json, write_yaml
from tests import research_fixtures as fixtures
from tests.research_fixtures import composed_generation


def setUpModule():
    # These tests follow a dossier a model composes and audits (prompt generation 2), as runs started before
    # 2026-10-01 still do; the assembled dossier of a run started now has its own tests in test_question_research.
    composed = composed_generation()
    composed.start()
    unittest.addModuleCleanup(composed.stop)


class PartlySupportedTests(unittest.TestCase):
    """The clauses a review found not covered reach the script from a new dossier and from a finished run alike (lead's
    decision of the 2026-12-23 review: 552 of 1,179 findings of four finished runs carry one)."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name).resolve()
        self.dossier = ResearchDossier(topic="T", scope_note="S", coverage=[], open_questions=[], findings=[Finding(
            id=f"task_a__{name}", kind="claim", statement="S", evidence=[Evidence(reference="src_a#s1", excerpt="E")])
            for name in ("f_1", "f_2")])
        self.receipts = {"finding_support": [
            {"finding_id": "task_a__f_1", "unsupported_clauses": ["in all populations", "since 1990"]},
            {"finding_id": "task_a__f_2", "unsupported_clauses": []}, {"finding_id": "task_gone__f_1", "unsupported_clauses": ["x"]}]}

    def test_the_dossier_the_review_and_the_quality_report_are_read_in_that_order(self):
        self.assertEqual(partly_supported(self.dossier, self.work), {}, "nothing is on file")
        write_json(self.work / "research_quality_gate.json", {"review_limitations": [{"task_id": "task_a", "limitations": [
            {"finding_id": "f_1", "kind": "partial_support", "text": "f_1: nicht vollständig gestützt: in all populations (Reason.)"},
            {"finding_id": "f_2", "kind": "partial_support", "clauses": ["since 1990"], "text": "f_2: nicht vollständig gestützt: x (y)"},
            {"finding_id": "", "kind": "issue", "text": "Another note."}]}]})
        self.assertEqual(partly_supported(self.dossier, self.work),
                         {"task_a__f_1": ["in all populations (Reason.)"], "task_a__f_2": ["since 1990"]})
        write_json(self.work / "complete_research/source_review.json", self.receipts)
        self.assertEqual(partly_supported(self.dossier, self.work), {"task_a__f_1": ["in all populations", "since 1990"]})
        own = self.dossier.model_copy(update={"unsupported_clauses": {"task_a__f_2": ["its own"], "task_gone__f_1": ["x"]}})
        self.assertEqual(partly_supported(own, self.work), {"task_a__f_2": ["its own"]})

    def test_an_unreadable_review_never_stops_the_script(self):
        (self.work / "complete_research").mkdir()
        for text in ("{", "[]", "null"):
            (self.work / "complete_research/source_review.json").write_text(text, encoding="utf-8")
            with self.subTest(text=text):
                self.assertEqual(partly_supported(self.dossier, self.work), {})

    def test_the_field_changes_neither_an_older_dossier_nor_a_model_s_schema(self):
        self.assertNotIn("unsupported_clauses", self.dossier.model_dump())
        self.assertNotIn("unsupported_clauses", json.dumps(ResearchDossier.model_json_schema()))
        own = self.dossier.model_copy(update={"unsupported_clauses": {"task_a__f_1": ["x"]}})
        self.assertEqual(ResearchDossier.model_validate_json(own.model_dump_json()), own)


class ResearchQualityTests(fixtures.ResearchProjectCase):

    def test_new_research_checks_every_original_question_not_only_discovery(self):
        self.config.central_question = "The central question"
        self.config.focus_questions = ["An overlooked foundation", "A competing explanation"]
        write_yaml(self.root / "project.yaml", self.config.model_dump())
        seen = []
        def model(prompt, schema, directory, **kwargs):
            if schema is ResearchAssessment:
                seen.extend(json.loads(prompt.splitlines()[-1])["brief"]["requirements"])
            return self.model(prompt, schema, directory, **kwargs)
        with patch("podcast_automate.research.CodexAdapter.structured", side_effect=model):
            run = run_research(self.root)
        self.assertEqual(run.status, "completed")
        self.assertEqual([r["question"] for r in seen], [self.config.central_question, *self.config.focus_questions])
        self.assertEqual(len(seen), 3)
        self.assertTrue(outputs_valid(self.root, run.stages["completeness"]))

    def completed_data(self):
        with patch("podcast_automate.research.CodexAdapter.structured", side_effect=self.model):
            run = run_research(self.root)
        _, dossier, discovery, index, context = load_research(self.root, self.config)
        assessment = fixtures.assessment_from_prompt(json.dumps({"brief": {"requirements": requirements_for(self.config)}}))
        return run, dossier, discovery, index, context, assessment

    def test_green_review_cannot_hide_partial_coverage_or_unanswered_work(self):
        _, dossier, discovery, index, _, assessment = self.completed_data()
        dossier.coverage[0].status = "partial"
        dossier.coverage[0].gap = "Missing actual source text."
        dossier.open_questions = ["Missing another approved topic."]
        result = quality_report(self.config, dossier, discovery, index, assessment)
        self.assertFalse(result["passed"])
        self.assertEqual(len(result["blocking_gaps"]), 2)

    def test_a_gap_with_unread_corpus_hits_blocks_and_a_read_one_does_not(self):
        _, dossier, discovery, index, _, assessment = self.completed_data()
        hit = {"reference": index.sources[0].id + "#" + index.sources[0].sections[0].id,
               "title": index.sources[0].title, "key_term_matches": 2, "preview": "..."}
        row = {"gap_id": "gap_one", "text": "The mechanism is missing.", "key_terms": ["mechanism"],
               "hits": [hit], "status": "hits_unread"}
        blocked = quality_report(self.config, dossier, discovery, index, assessment, gap_probes=[row])
        self.assertFalse(blocked["passed"])
        self.assertEqual(len(blocked["blocking_gaps"]), 1)
        self.assertIn(hit["reference"], blocked["blocking_gaps"][0])
        self.assertEqual(blocked["gap_probes"], [row])
        for status in ("hits_read_confirmed", "no_hits", "resolved"):
            with self.subTest(status=status):
                result = quality_report(self.config, dossier, discovery, index, assessment,
                                        gap_probes=[{**row, "status": status}])
                self.assertEqual(result["blocking_gaps"], [])
                self.assertTrue(result["passed"])

    def test_the_rendered_report_explains_the_corpus_probe(self):
        from podcast_automate.research_quality import render_quality
        _, dossier, discovery, index, _, assessment = self.completed_data()
        row = {"gap_id": "gap_one", "text": "The mechanism is missing.", "key_terms": ["mechanism"],
               "hits": [{"reference": "src_a#sec_b", "title": "A", "key_term_matches": 2, "preview": "..."}],
               "status": "hits_read_confirmed"}
        text = render_quality(quality_report(self.config, dossier, discovery, index, assessment, gap_probes=[row]))
        self.assertIn("## Korpusprobe der Lücken", text)
        self.assertIn("Treffer gelesen, Lücke bestätigt", text)
        self.assertIn("src_a#sec_b", text)
        self.assertNotIn("## Korpusprobe", render_quality(
            quality_report(self.config, dossier, discovery, index, assessment)))

    def test_missing_requirement_or_unknown_finding_cannot_pass(self):
        _, dossier, discovery, index, _, assessment = self.completed_data()
        for broken in (assessment.model_copy(update={"requirements": []}), assessment.model_copy(deep=True)):
            if broken.requirements:
                broken.requirements[0].finding_ids = ["invented"]
            with self.assertRaises(AppError):
                quality_report(self.config, dossier, discovery, index, broken)

    def test_a_synthesis_relation_named_as_a_finding_stands_for_the_findings_it_compares(self):
        _, dossier, discovery, index, _, assessment = self.completed_data()
        first = dossier.findings[0]
        dossier = dossier.model_copy(update={"findings": [first, first.model_copy(update={"id": "f_other"})], "synthesis": [
            SynthesisRelation(id="syn_first_vs_other", finding_ids=[first.id, "f_other"], dimension="scope", relation="no_material_conflict",
                              conditions="Same fixture conditions.", evidence_refs=[first.evidence[0].reference], resolution="not_applicable",
                              explanation="Both findings state the same fixture definition.", basis="editorial_synthesis")]})
        assessment.requirements[0].finding_ids = ["syn_first_vs_other", first.id]
        report = quality_report(self.config, dossier, discovery, index, assessment)
        self.assertEqual(report["requirements"][0]["finding_ids"], [first.id, "f_other"])
        # An ID that names nothing in the dossier is still refused, and the refusal names it for the retry.
        assessment.requirements[0].finding_ids = ["invented"]
        with self.assertRaises(AppError) as refused:
            quality_report(self.config, dossier, discovery, index, assessment)
        self.assertIn("invented", str(refused.exception))

    def test_limitation_only_and_upload_only_answers_cannot_pass(self):
        _, dossier, discovery, index, _, assessment = self.completed_data()
        dossier.findings[0].kind = "limitation"
        self.assertFalse(quality_report(self.config, dossier, discovery, index, assessment)["passed"])
        dossier.findings[0].kind = "definition"
        index.sources[0].url = index.sources[0].final_url = ""
        self.assertFalse(quality_report(self.config, dossier, discovery, index, assessment)["passed"])

    def test_preserves_cited_passages_when_selecting_context_for_new_gaps(self):
        _, dossier, discovery, index, _, _ = self.completed_data()
        source = index.sources[0]
        source.sections += [SourceSection(id=f"sec_new_{i}", text=("new gap irrelevant " * 80)) for i in range(120)]
        selected = source_context(index, discovery, retained_dossier=dossier, extra_queries=["new gap irrelevant"])
        self.assertIn(dossier.findings[0].evidence[0].reference, [s["reference"] for d in selected for s in d["sections"]])

    def test_a_provided_copy_keeps_its_citation_in_the_model_context(self):
        # Without it a copy without an address was read as the editor's own notes (research_evidence.user_notes).
        _, _, discovery, index, _, _ = self.completed_data()
        source = index.sources[0]
        self.assertNotIn("citation", source_context(index, discovery)[0], "every other source reads as before")
        source.url = source.final_url = ""
        self.assertTrue(user_notes(source_context(index, discovery)[0]))
        source.citation = "Kuran: Private Truths, Public Lies (1995)"
        row = source_context(index, discovery)[0]
        self.assertEqual(row["citation"], source.citation)
        self.assertFalse(user_notes(row))

    def test_legacy_research_without_scope_gate_cannot_start_plan(self):
        run, *_ = self.completed_data()
        path = self.root / "runs" / run.run_id / "run_manifest.yaml"
        data = read_yaml(path)
        del data["stages"]["completeness"]
        write_yaml(path, data)
        with self.assertRaises(AppError) as error:
            load_research(self.root, self.config)
        self.assertEqual(error.exception.code, "research_coverage_incomplete")

    def test_modified_completed_evidence_blocks_plan(self):
        run, *_ = self.completed_data()
        path = self.root / "runs" / run.run_id / "complete_research/dossier.json"
        path.write_text("changed", encoding="utf-8")
        with self.assertRaises(AppError) as error:
            load_research(self.root, self.config)
        self.assertEqual(error.exception.code, "invalid_research")

    def test_new_incomplete_run_cannot_fall_back_to_previous_passed_dossier(self):
        original, *_ = self.completed_data()
        original_briefing = (self.root / "research/research_briefing.md").read_bytes()
        self.config.research_limits.search_rounds = 1
        write_yaml(self.root / "project.yaml", self.config.model_dump())
        def blocked(*args, **kwargs):
            raise AppError("Missing sources", code="research_coverage_incomplete", status="blocked")
        with patch("podcast_automate.research.CodexAdapter.structured", side_effect=blocked):
            new = run_research(self.root)
        self.assertEqual(new.status, "blocked")
        self.assertEqual(json.loads((self.root / "research/latest.json").read_text())["run_id"], original.run_id)
        self.assertEqual((self.root / "research/research_briefing.md").read_bytes(), original_briefing)
        with self.assertRaises(AppError) as error:
            load_research(self.root, self.config)
        self.assertEqual(error.exception.code, "research_coverage_incomplete")

    def test_extra_focus_question_requires_a_new_quality_assessment(self):
        self.completed_data()
        self.config.focus_questions = ["A new core requirement"]
        with self.assertRaises(AppError) as error:
            load_research(self.root, self.config)
        self.assertEqual(error.exception.code, "inputs_changed")


if __name__ == "__main__":
    unittest.main()
