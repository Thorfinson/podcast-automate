"""Adversarial receipt checks; these test gates, not model scientific accuracy."""
import copy
import io
import json
import unittest

from pydantic import ValidationError
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject

from podcast_automate.call_activity import contract_rejection
from podcast_automate.errors import AppError
from podcast_automate.evidence_models import FindingSupport, ResearchObjection, SynthesisRelation
from podcast_automate.models import Contract, EpisodeScript
from podcast_automate.question_dependencies import ordered_tasks, outdated_dependents
from podcast_automate.question_research import answer_errors
from podcast_automate.question_scope import QuestionScopeReview, scoped_plan
from podcast_automate.research_evidence import (support_errors, concentration, validate_synthesis, validate_objection,
                                                claim_changes, quotable, verbatim)
from podcast_automate.research_ledger import read_value, save_value
from podcast_automate.research_models import Finding, ResearchDiscovery, ResearchDossier
from podcast_automate.research_patches import DossierPatch, apply_patch
from podcast_automate.research_reader import SourceReader
from podcast_automate.research_review import Resolution, SourceReview
from podcast_automate.research_tasks import AnswerReview, QuestionPlan, ResearchDecision
from podcast_automate.script_evidence import validate_claim_checks
from podcast_automate.script_models import ScriptReview
from podcast_automate.sources import extract
from podcast_automate.storage import digest
from tests.question_fixtures import answer_for, task_value, support_receipts, script_checks
from tests.script_fixtures import example_script
from tests import research_fixtures
from tests import test_question_research as fixtures


def own_model_validators(contract):
    inherited = set()
    for base in contract.__bases__:
        inherited |= set(getattr(getattr(base, "__pydantic_decorators__", None), "model_validators", {}))
    return set(contract.__pydantic_decorators__.model_validators) - inherited


class ContractRuleTests(unittest.TestCase):
    """A cross-field rule of an output contract cannot go into the JSON schema the model sees, so its
    violation must be a named, correctable rejection and never a run-ending schema failure. Every
    contract that defines such a rule needs a violating example here; the enumeration fails otherwise."""

    SETTINGS = {"TopicBrief", "AudioChoice"}  # operator settings, never model output
    # Rules that normalise instead of refusing; each has its own test below (Finding: a lone illustration half).
    NORMALISED = {"Finding"}

    def violations(self):
        receipt = support_receipts([f.model_dump() for f in answer_for("src_one#s_one").findings],
                                   [{"source_id": "src_one", "sections": [{"reference": "src_one#s_one", "text": "x"}]}])
        discovery = research_fixtures.discovery(count=1).model_dump()
        script = example_script().model_dump()
        return {
            FindingSupport: {**receipt["finding_support"][0], "verdict": "partially_supported", "unsupported_clauses": []},
            ResearchObjection: dict(id="obj_x", rule="support", task_id="", criterion_index=None, finding_ids=["f_energy"],
                                    evidence_refs=[], missing_evidence="", reason="r", correction="c",
                                    closure_condition="c", resolution="revise"),
            ResearchDiscovery: {**discovery, "questions": discovery["questions"] * 2},
            # A model writes at most MAX_FINDINGS; only an assembled dossier holds more (question_synthesis).
            ResearchDossier: dict(topic="t", scope_note="s", coverage=[], open_questions=[], findings=[
                dict(id=f"f_{n}", kind="claim", statement="s", evidence=[dict(reference="src_one#s_one", excerpt="e")])
                for n in range(121)]),
            Resolution: dict(resolution="revise", search_queries=["energy"]),
            EpisodeScript: {**script, "segments": [{**script["segments"][0], "chapter_id": "scene_other"}]},
        }

    def test_every_output_contract_rule_is_a_named_correctable_rejection(self):
        violations = self.violations()
        found, pending = set(), [Contract]
        while pending:
            for contract in pending.pop().__subclasses__():
                if own_model_validators(contract) and contract.__name__ not in self.SETTINGS | self.NORMALISED:
                    found.add(contract)
                pending.append(contract)
        self.assertEqual({c.__name__ for c in found}, {c.__name__ for c in violations},
                         "a contract gained or lost a cross-field rule: add or remove its violating example")
        for contract, example in violations.items():
            with self.subTest(contract=contract.__name__):
                with self.assertRaises(ValidationError) as caught:
                    contract.model_validate(example)
                failure = contract_rejection(caught.exception, example, provider="Test")
                self.assertEqual((failure.code, failure.status), ("rejected_output", "blocked"))
                self.assertEqual(failure.details["payload"], example)
                self.assertTrue(failure.details["defects"])
                first = failure.details["defects"][0]["msg"].removeprefix("Value error, ").rstrip(".")
                self.assertIn(first, str(failure))
                self.assertIn("corrected", str(failure))

    def test_a_lone_illustration_half_is_dropped_instead_of_refused(self):
        # Transformer, 2026-10-02: four reader calls were refused for a rule no prompt states; an illustration
        # without its limits must still never reach the script, and a pair stays as written.
        base = dict(id="f_x", kind="definition", statement="s", evidence=[dict(reference="src_one#s_one", excerpt="e")])
        for illustration, limit in (("an example", ""), ("", "only in theory"), ("an example", "  ")):
            with self.subTest(illustration=illustration, limit=limit):
                finding = Finding.model_validate({**base, "illustration": illustration, "illustration_limit": limit})
                self.assertEqual((finding.illustration, finding.illustration_limit), ("", ""))
        paired = Finding.model_validate({**base, "illustration": "an example", "illustration_limit": "only in theory"})
        self.assertEqual((paired.illustration, paired.illustration_limit), ("an example", "only in theory"))
        self.assertEqual(Finding.model_validate(base).model_dump(), paired.model_copy(
            update={"illustration": "", "illustration_limit": ""}).model_dump())


class EvidenceContractTests(unittest.TestCase):
    def setUp(self):
        self.findings = answer_for("src_one#s_one").findings
        self.context = [{"source_id": "src_one", "sections": [{"reference": "src_one#s_one",
            "text": "Models assign an energy to each configuration in this example."}]}]
        self.receipts = support_receipts([f.model_dump() for f in self.findings], self.context)

    def review(self, **changes):
        return SourceReview(issues=[], limitations=[], **{**copy.deepcopy(self.receipts), **changes})

    def dossier(self, synthesis=()):
        return ResearchDossier(topic="Fixture", scope_note="Synthetic evidence, no research claim.",
            findings=self.findings, coverage=[], open_questions=[], synthesis=list(synthesis))

    def test_missing_and_unknown_finding_receipts_fail_closed_while_repeats_collapse_conservatively(self):
        for rows in ([], [{**self.receipts["finding_support"][0], "finding_id": "f_unknown"}]):
            with self.subTest(rows=rows), self.assertRaises(AppError):
                support_errors(self.findings, self.review(finding_support=rows), self.context)
        # An identical repeat is a shape defect that costs no call; a differing repeat keeps the worse verdict.
        self.assertEqual(support_errors(self.findings, self.review(finding_support=self.receipts["finding_support"] * 2),
                                        self.context), [])
        contradicted = {**self.receipts["finding_support"][0], "verdict": "contradicted",
                        "unsupported_clauses": ["Configurations are assigned energies."]}
        review = self.review(finding_support=[self.receipts["finding_support"][0], contradicted])
        self.assertTrue(support_errors(self.findings, review, self.context))

    def test_valid_anchor_does_not_cancel_unsupported_clause(self):
        review = self.review()
        review.finding_support[0].verdict = "partially_supported"
        review.finding_support[0].unsupported_clauses = ["The method is effective in all populations."]
        # Tiered: the clause is not silently accepted, it becomes a recorded limitation of a passing answer.
        limitations = []
        self.assertEqual(support_errors(self.findings, review, self.context, limitations=limitations), [])
        self.assertEqual(limitations[0]["finding_id"], "f_energy")
        self.assertEqual(limitations[0]["kind"], "partial_support")
        self.assertIn("The method is effective in all populations.", limitations[0]["text"])
        # The clauses stand apart from the reason, for the script (research_quality.partly_supported).
        self.assertEqual(limitations[0]["clauses"], ["The method is effective in all populations."])
        for verdict in ("contradicted", "insufficient_context"):
            review.finding_support[0].verdict = verdict
            with self.subTest(verdict=verdict):
                self.assertTrue(support_errors(self.findings, review, self.context, limitations=[]))

    def test_a_quote_differing_only_in_pdf_typography_is_verbatim(self):
        # Ligatures, curly quotes, dash variants, a soft hyphen and a line-break hyphenation come from
        # the extraction; the model types plain characters. Wording still has to match.
        section = ("We ﬁnd that the “ﬁnancial” reces- sion path — as the non­bank data show — "
                   "is about 4% lower than the normal recession path.")
        for quote in ('We find that the "financial" recession path', "path - as the nonbank data show - is about 4% lower",
                      "the non-bank data"):
            with self.subTest(quote=quote):
                self.assertIn(quotable(quote), quotable(section))
        for quote in ("We find that the recession path", "the financial recession path is 4% lower"):
            with self.subTest(quote=quote):
                self.assertNotIn(quotable(quote), quotable(section))
                self.assertFalse(verbatim(quote, section))

    def test_a_quote_whose_cut_turns_the_source_around_is_not_verbatim(self):
        """Review 2026-12-23: the check compared letters only, so a quote cut out of a negated word or out of a longer
        number passed as the source's wording."""
        for quote, section in (("effective against it", "The drug was ineffective against it."),
                               ("5 % of all", "It fell by 15 % of all cases."), ("5 % of all", "It fell by 1.5 % of all cases."),
                               ("in the year 19", "in the year 1994"), ("0.3 points", "It moved by −0.3 points."),
                               ("1020 people", "Groups of 10–20 people."), ("so", "so it is")):
            with self.subTest(quote=quote, section=section):
                self.assertFalse(verbatim(quote, section))
        # The same words standing on their own elsewhere, and cuts a text layer makes, are still the source's wording.
        for quote, section in (("effective against it", "Not ineffective: it is effective against it."),
                               ("as money", "They count a loanas money here."), ("in 1845", "in 1845.4 The note"),
                               ("10-20 people", "Groups of 10 – 20 people."), ("COVID-19 wave", "the COVID-\n19 wave"),
                               ("3 tests were run", "- 3 tests were run")):
            with self.subTest(quote=quote, section=section):
                self.assertTrue(verbatim(quote, section))

    def test_a_quote_differing_only_in_guillemets_is_verbatim(self):
        # 2026-10-02: German books quote »so« and ›so‹; the model's "so" was refused and asked again.
        section = "Er nennt das »die Grenze des Wachstums« und spricht von ›Sachzwängen‹ – nicht von Gesetzen."
        for quote in ('Er nennt das "die Grenze des Wachstums"', "von 'Sachzwängen' - nicht", "«die Grenze des Wachstums»"):
            with self.subTest(quote=quote):
                self.assertTrue(verbatim(quote, section))
        self.assertFalse(verbatim('Er nennt das "die Grenzen des Wachstums"', section))

    def test_a_shape_defect_names_the_findings_and_sources_it_concerns(self):
        # Ontologies, 2026-10-01: t02's review was refused seven times for "every cited source" without being told which.
        self.findings[0].evidence.append(self.findings[0].evidence[0].model_copy(update={"reference": "src_two#s_two"}))
        self.context.append({"source_id": "src_two", "sections": [{"reference": "src_two#s_two", "text": "Second source."}]})
        self.receipts = support_receipts([f.model_dump() for f in self.findings], self.context)
        cases = (
            (dict(source_assessments=self.receipts["source_assessments"][:1]), "every cited source exactly once. Missing: src_two."),
            (dict(source_assessments=[*self.receipts["source_assessments"],
                                      {**self.receipts["source_assessments"][0], "source_id": "src_three"}]),
             "Not cited by any finding: src_three."),
            (dict(finding_support=[]), "every finding exactly once. Missing: f_energy."),
            (dict(source_assessments=[{**self.receipts["source_assessments"][0], "evidence_refs": ["src_two#s_two"]},
                                      self.receipts["source_assessments"][1]]), "src_one names: src_two#s_two."),
        )
        for changes, named in cases:
            with self.subTest(named=named), self.assertRaises(AppError) as caught:
                support_errors(self.findings, self.review(**changes), self.context)
            self.assertIn(named, str(caught.exception))

    def test_a_final_review_attempt_is_settled_conservatively_and_a_good_one_stays_as_it_is(self):
        from podcast_automate.research_evidence import settle_receipts
        self.findings[0].evidence.append(self.findings[0].evidence[0].model_copy(update={"reference": "src_two#s_two"}))
        self.context.append({"source_id": "src_two", "sections": [{"reference": "src_two#s_two", "text": "Second source."}]})
        self.receipts = support_receipts([f.model_dump() for f in self.findings], self.context)
        good = self.review()
        before = good.model_dump()
        self.assertEqual(settle_receipts(good, self.findings, self.context), ([], []))
        self.assertEqual(good.model_dump(), before)
        # An unassessed source, an assessment of an uncited one, an ungrounded reference and an unfounded independence.
        first = {**self.receipts["source_assessments"][0], "evidence_refs": ["src_one#s_one", "src_two#s_two"],
                 "independence": "independent"}
        review = self.review(source_assessments=[first, {**first, "source_id": "src_three"}])
        notes, unreviewed = settle_receipts(review, self.findings, self.context)
        self.assertEqual(unreviewed, [])
        self.assertEqual(support_errors(self.findings, review, self.context), [])
        assessments = {a.source_id: a for a in review.source_assessments}
        self.assertEqual(sorted(assessments), ["src_one", "src_two"])
        self.assertEqual((assessments["src_one"].evidence_refs, assessments["src_one"].independence), (["src_one#s_one"], "unknown"))
        self.assertEqual((assessments["src_two"].independence, assessments["src_two"].roles), ("unknown", ["unknown"]))
        self.assertTrue(notes and all(note["kind"] == "review_normalised" for note in notes))
        self.assertTrue(any("src_two" in note["text"] for note in notes))
        # A finding the review never judged is not supported: it blocks instead of passing unchecked.
        review = self.review(finding_support=[{**self.receipts["finding_support"][0], "finding_id": "f_other"}])
        notes, unreviewed = settle_receipts(review, self.findings, self.context)
        self.assertEqual(unreviewed, ["f_energy"])
        self.assertEqual(review.finding_support[0].verdict, "insufficient_context")
        self.assertTrue(support_errors(self.findings, review, self.context))

    def test_a_provided_copy_of_a_published_work_can_be_an_independent_test(self):
        # 2026-10-02: a provided work has no address, and the check took it for the editor's notes.
        self.findings[0].evidence.append(self.findings[0].evidence[0].model_copy(update={"reference": "src_two#s_two"}))
        self.context = [{"source_id": "src_one", "url": "https://example.org/one", "text_hash": "one",
                         "sections": self.context[0]["sections"]},
                        {"source_id": "src_two", "url": "", "citation": "Author: Book (2001)", "text_hash": "two",
                         "sections": [{"reference": "src_two#s_two", "text": "A replication."}]}]
        self.receipts = support_receipts([f.model_dump() for f in self.findings], self.context)
        review = self.review()
        for n, source in enumerate(review.source_assessments):
            source.roles = ["empirical_test"]
            source.work_id, source.evidence_family, source.independence = f"doi:{n}", f"dataset_{n}", "independent"
        receipt = review.finding_support[0]
        receipt.empirical_status = "independently_tested"
        receipt.independent_evidence_refs = list(receipt.references)
        self.assertEqual(support_errors(self.findings, review, self.context), [])
        self.context[1].pop("citation")
        self.assertTrue(support_errors(self.findings, review, self.context), "notes without a citation stay notes")
        self.context[1]["citation"], self.context[1]["type"] = "Author: Book (2001)", "idea"
        self.assertTrue(support_errors(self.findings, review, self.context), "an idea source stays an idea source")

    def test_a_quote_across_the_broken_words_of_a_scan_is_verbatim(self):
        # Asimov, 2026-09-30: the text layer of the Max-Neef scan splits words, and every quote was rejected.
        section = ("needs not only indicate deprivations but also, and at the same time, individual and collective "
                   "human p otential. Need s according to existential categorie s. Being anti - author itarian in the "
                   "sense that the matr ix is merely illustrative and not normative.")
        for quote in ("individual and collective human potential", "Needs according to existential categories",
                      "Being antiauthoritarian", "the matrix is merely illustrative and not normative"):
            with self.subTest(quote=quote):
                self.assertTrue(verbatim(quote, section))
        # Other letters, another order and an ellipsis still fail.
        for quote in ("collective human potentials", "the matrix is illustrative and not normative",
                      "needs not only indicate ... human potential", "human potential and collective"):
            with self.subTest(quote=quote):
                self.assertFalse(verbatim(quote, section))

    def test_a_supported_verdict_with_named_clauses_is_partially_supported_by_construction(self):
        # The clause list is the judgement; the verdict summarises it instead of being policed.
        row = {**self.receipts["finding_support"][0], "verdict": "supported",
               "unsupported_clauses": ["Year and publisher come from URL metadata, not from a read passage."]}
        review = self.review(finding_support=[row])
        self.assertEqual(review.finding_support[0].verdict, "partially_supported")
        limitations = []
        self.assertEqual(support_errors(self.findings, review, self.context, limitations=limitations), [])
        self.assertEqual(limitations[0]["kind"], "partial_support")
        self.assertIn("URL metadata", limitations[0]["text"])
        # The judgements that only the reviewer can make keep their rules.
        for change in ({"verdict": "partially_supported"}, {"verdict": "contradicted"},
                       {"empirical_status": "independently_tested"}):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                self.review(finding_support=[{**self.receipts["finding_support"][0], **change}])

    def test_a_receipt_over_some_cited_passages_is_accepted_with_the_omission_recorded(self):
        self.findings[0].evidence.append(self.findings[0].evidence[0].model_copy(update={"reference": "src_one#s_two"}))
        self.context[0]["sections"] += [{"reference": "src_one#s_two", "text": "Models assign an energy again."},
                                        {"reference": "src_one#s_three", "text": "Another passage read for this question."}]
        self.receipts = support_receipts([f.model_dump() for f in self.findings], self.context)
        review = self.review()
        # The trace's rejected shape: a receipt over one of the finding's two cited passages.
        review.finding_support[0].references = ["src_one#s_one"]
        limitations = []
        self.assertEqual(support_errors(self.findings, review, self.context, limitations=limitations), [])
        self.assertEqual(limitations, [{"finding_id": "f_energy", "kind": "unassessed_references",
                                        "text": "f_energy: Belegstellen nicht einzeln geprüft: src_one#s_two."}])
        review.finding_support[0].references = ["src_one#s_one", "src_one#s_one", "src_one#s_three"]
        self.assertEqual(support_errors(self.findings, review, self.context), [])
        for refs in ([], ["src_one#s_unread"], ["src_one#s_three"], ["src_one#s_one", "src_two#s_elsewhere"]):
            review.finding_support[0].references = refs
            with self.subTest(refs=refs), self.assertRaises(AppError):
                support_errors(self.findings, review, self.context)

    def test_aggregate_pass_cannot_override_semantic_failure(self):
        review = AnswerReview(criteria=[dict(index=0, passed=True, reason="Fixture criterion.")],
            supported=True, source_adequacy=True, issues=[], **self.receipts)
        review.finding_support[0].contract_preserved = False
        self.assertTrue(support_errors(self.findings, review, self.context))

    def test_definition_can_pass_without_independence_or_doi(self):
        self.assertEqual(support_errors(self.findings, self.review(), self.context), [])

    def test_unknown_and_unread_source_assessments_cannot_pass(self):
        for field, value in (("source_id", "src_other"), ("evidence_refs", ["src_one#s_unread"])):
            review = self.review()
            setattr(review.source_assessments[0], field, value)
            with self.subTest(field=field), self.assertRaises(AppError):
                support_errors(self.findings, review, self.context)

    def test_duplicate_work_is_not_independent_confirmation(self):
        self.findings[0].evidence.append(self.findings[0].evidence[0].model_copy(update={"reference": "src_two#s_two"}))
        self.context.append({"source_id": "src_two", "sections": [{"reference": "src_two#s_two", "text": "Same study in a repository."}]})
        self.receipts = support_receipts([f.model_dump() for f in self.findings], self.context)
        review = self.review()
        for source in review.source_assessments:
            source.roles = ["empirical_test"]
            source.work_id, source.evidence_family, source.independence = "doi:one", "dataset_one", "shared"
        receipt = review.finding_support[0]
        receipt.empirical_status = "independently_tested"
        receipt.independent_evidence_refs = list(receipt.references)
        self.assertTrue(support_errors(self.findings, review, self.context))
        for n, source in enumerate(review.source_assessments):
            source.work_id, source.evidence_family, source.independence = f"doi:{n}", f"dataset_{n}", "independent"
        self.assertEqual(support_errors(self.findings, review, self.context), [])
        review.source_assessments[0].work_id = "https://doi.org/10.123/TEST"
        review.source_assessments[1].work_id = "doi:10.123/test"
        self.assertTrue(support_errors(self.findings, review, self.context))
        review.source_assessments[1].work_id = "doi:10.123/other"
        for context in self.context:
            context["text_hash"] = "identical_text"
        self.assertTrue(support_errors(self.findings, review, self.context))

    def test_lost_scope_and_causality_upgrade_are_recorded(self):
        before = copy.deepcopy(self.findings)
        self.findings[0].claim_contract.relation = "causal"
        self.findings[0].claim_contract.scope = ["All contexts"]
        changes = claim_changes(before, self.findings)
        self.assertIn("claim_contract", changes[0]["changed_fields"])
        review = self.review()
        review.finding_support[0].contract_preserved = False
        self.assertTrue(support_errors(self.findings, review, self.context))

    def test_concentration_reports_unknown_denominators_without_blocking(self):
        review = self.review()
        second = review.source_assessments[0].model_copy(update={"source_id": "src_two", "geography": "Region A"})
        report = concentration([review.source_assessments[0], second])
        self.assertEqual(report["dimensions"]["geography"]["unknown"], 1)
        self.assertEqual(report["dimensions"]["geography"]["largest_share_of_known"], 1.0)
        self.assertTrue(report["advisory_only"])

    def relation(self, **changes):
        self.findings = [self.findings[0], self.findings[0].model_copy(update={"id": "f_two"})]
        return SynthesisRelation.model_validate(dict(id="rel_one", finding_ids=["f_energy", "f_two"], dimension="Response",
            relation="conditional_difference", comparability="different_conditions", conditions="Different time scales.",
            evidence_refs=["src_one#s_one"], resolution="unresolved", explanation="Timescales differ; no direct contradiction.",
            basis="editorial_synthesis", **changes))

    def test_different_time_scales_are_not_a_direct_contradiction(self):
        relation = self.relation()
        validate_synthesis(self.dossier([relation]), self.context)
        relation.relation = "contradiction"
        with self.assertRaises(AppError):
            validate_synthesis(self.dossier([relation]), self.context)

    def test_synthesis_needs_known_findings_and_their_read_evidence(self):
        relation = self.relation()
        relation.evidence_refs = ["src_unread#s_one"]
        with self.assertRaises(AppError):
            validate_synthesis(self.dossier([relation]), self.context)

    def test_patch_cannot_rewrite_unrelated_synthesis(self):
        relation = self.relation()
        patch = DossierPatch(updates=[], additions=[], coverage_updates=[], resolved_open_questions=[],
                             new_open_questions=[], removed_synthesis_ids=[relation.id])
        with self.assertRaises(AppError):
            apply_patch(self.dossier([relation]), patch, {"f_unrelated"})

    def test_objection_requires_evidence_or_specific_missing_evidence(self):
        with self.assertRaises(ValidationError):
            ResearchObjection(id="obj_one", rule="support", task_id="", finding_ids=["f_energy"],
                evidence_refs=[], missing_evidence="", reason="More research", correction="Research",
                closure_condition="Good enough", resolution="research")

    def test_objection_cannot_reopen_unrelated_task_by_shared_requirement(self):
        tasks = QuestionPlan(tasks=[task_value(), task_value("task_other")]).tasks
        objection = ResearchObjection(id="obj_one", rule="support", task_id="task_other", finding_ids=["f_energy"],
            evidence_refs=["src_one#s_one"], missing_evidence="", reason="Unsupported clause", correction="Remove clause",
            closure_condition="Full remaining claim is supported", resolution="revise")
        with self.assertRaises(AppError):
            validate_objection(objection, tasks, self.findings, self.context,
                               target_task="task_other", owners={"f_energy": ["task_definition"]})

    def test_script_requires_every_segment_and_real_quotes(self):
        script = example_script()
        review = ScriptReview(issues=[], limitations=[])
        with self.assertRaises(AppError):
            validate_claim_checks(review, script, self.findings)
        review = ScriptReview(issues=[], limitations=[], claim_checks=script_checks(json.dumps({"script": script.model_dump()})))
        self.assertEqual(validate_claim_checks(review, script, self.findings), [])
        review.claim_checks[0].quote = "Invented quotation"
        with self.assertRaises(AppError):
            validate_claim_checks(review, script, self.findings)

    def test_a_quote_cut_from_mid_sentence_may_recase_its_first_letter_and_nothing_else(self):
        """D-208, Geld S2 ep_013 (2026-11-12): two reviews of 195 receipts each failed on one quote that began a cut
        sentence with a capital ("Ganz recht hatte ich" for "Und ganz recht hatte ich"), and the run stopped."""
        from podcast_automate.script_evidence import quoted
        text = "Behalt sie. Und ganz recht hatte ich auch nicht."
        self.assertTrue(quoted("Ganz recht hatte ich auch nicht.", text))
        self.assertTrue(quoted("und ganz recht", text), "a lowercased first letter as well")
        for wrong in ("Ganz Recht hatte ich", "ganz recht hatte er", "Recht ganz hatte ich", "Ganz recht … nicht."):
            self.assertFalse(quoted(wrong, text), wrong)
        # Codex review on #26: the first letter counts after an opening quotation mark too, but not after a digit.
        self.assertTrue(quoted("„Ganz recht“", "Er sagt „ganz recht“ und geht."))
        self.assertTrue(quoted("(Und dann", "Sie zahlt (und dann geht sie)."))
        self.assertFalse(quoted("1844 Kam der Aufstand", "Im Juni 1844 kam der Aufstand."))
        self.assertFalse(quoted("„…“", "Er sagt „ganz recht“."), "no letter to recase")
        script = example_script()
        review = ScriptReview(issues=[], limitations=[], claim_checks=script_checks(json.dumps({"script": script.model_dump()})))
        segment = next(s for s in script.segments if s.segment_id == review.claim_checks[1].segment_id)
        excerpt = " ".join(segment.text.split()[1:5])
        review.claim_checks[1].quote = excerpt[0].swapcase() + excerpt[1:]
        self.assertEqual(validate_claim_checks(review, script, self.findings), [])
        review.claim_checks[1].quote = excerpt[0].swapcase() + excerpt[1:].swapcase()
        with self.assertRaises(AppError, msg="a recased inner letter is no verbatim quote"):
            validate_claim_checks(review, script, self.findings)

    def test_a_rejected_receipt_names_its_segment_and_the_broken_rule(self):
        """Ontologies ep_006, 2026-09-29: three answers judged an invented scenario that cites findings as
        no_research_claim; the bare rejection never said which segment or rule, so no correction could fix it."""
        script = example_script()
        review = ScriptReview(issues=[], limitations=[], claim_checks=script_checks(json.dumps({"script": script.model_dump()})))
        review.claim_checks[0].verdict = "no_research_claim"
        review.claim_checks[1].quote = "Invented quotation"
        with self.assertRaises(AppError) as rejected:
            validate_claim_checks(review, script, self.findings)
        message = str(rejected.exception)
        self.assertIn("seg_001: no_research_claim is only for a segment without knowledge_refs; this segment cites "
                      "['f_energy'], so judge it preserved or drift against those findings.", message)
        self.assertIn("seg_002: the quote must be a verbatim excerpt of the segment's text.", message)
        self.assertEqual(rejected.exception.code, "invalid_script_evidence_review")

    def test_a_no_claim_receipt_on_a_segment_citing_findings_is_read_as_preserved_without_asking_again(self):
        """Asimov ep_010 and ep_014, 2026-09-29: each such slip re-asked the whole review, about eight minutes on Astra."""
        from podcast_automate.script_evidence import settle_receipts
        script = example_script()
        review = ScriptReview(issues=[], limitations=[], claim_checks=script_checks(json.dumps({"script": script.model_dump()})))
        review.claim_checks[0].verdict, review.claim_checks[0].finding_ids = "no_research_claim", []
        review.claim_checks[1].finding_ids = ["f_energy", "f_other"]
        settled = settle_receipts(review, script)
        self.assertEqual([(c.verdict, c.finding_ids) for c in settled.claim_checks],
                         [("preserved", ["f_energy"]), ("preserved", ["f_energy"])])
        self.assertEqual(validate_claim_checks(settled, script, self.findings), [])
        self.assertIn("seg_001, seg_002", settled.limitations[-1])
        # A drift stays a drift, and an invented quote is still asked again.
        review.claim_checks[1].verdict, review.claim_checks[1].changed_fields = "drift", ["scope"]
        review.claim_checks[0].quote = "Invented quotation"
        with self.assertRaises(AppError):
            validate_claim_checks(settle_receipts(review, script), script, self.findings)

    def test_script_drift_creates_actionable_issue_but_spoken_numbers_are_allowed(self):
        script = example_script()
        script.segments[1].text = "A quarter of this fixture group, twenty-five percent."
        review = ScriptReview(issues=[], limitations=[], claim_checks=script_checks(json.dumps({"script": script.model_dump()})))
        self.assertEqual(validate_claim_checks(review, script, self.findings), [])
        review.claim_checks[1].verdict = "drift"
        review.claim_checks[1].changed_fields = ["quantities", "scope"]
        self.assertEqual(validate_claim_checks(review, script, self.findings)[0].segment_ids, ["seg_002"])

    def test_pdf_reports_blank_table_and_equation_pages(self):
        writer = PdfWriter()
        page = writer.add_blank_page(width=600, height=800)
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
        stream = DecodedStreamObject()
        stream.set_data(("BT /F1 12 Tf 30 700 Td (Table 1. x = y. " + "Synthetic page text. " * 30 + ") Tj ET").encode())
        page[NameObject("/Contents")] = stream
        writer.add_blank_page(width=600, height=800)
        buffer = io.BytesIO()
        writer.write(buffer)
        coverage = extract(buffer.getvalue(), "application/pdf", "fixture.pdf")[2]["extraction_coverage"]
        self.assertEqual((coverage["pages_total"], coverage["pages_with_text"]), (2, 1))
        self.assertEqual(coverage["empty_pages"], [2])
        self.assertEqual(coverage["suspected_table_pages"], [1])
        self.assertEqual(coverage["suspected_equation_pages"], [1])


class SingleGroupTests(unittest.TestCase):
    """Descriptive only: this advisory names claims with one known source of authority."""

    def assessments(self, **groups):
        from podcast_automate.evidence_models import SourceAssessment
        return [SourceAssessment(source_id=source_id, roles=["original_definition"],
                                 evidence_refs=[f"{source_id}#sec_one"],
                                 rationale="Fixture.", work_id="", version="", evidence_family="",
                                 independence="unknown", method="", research_group=group, population="",
                                 geography="", period="", limitations=[])
                for source_id, group in groups.items()]

    def finding(self, identifier, kind, *sources):
        from podcast_automate.research_models import Evidence, Finding
        return Finding(id=identifier, kind=kind, statement="A synthetic statement.",
                       evidence=[Evidence(reference=f"{s}#sec_one", excerpt="A quote") for s in sources])

    def test_a_claim_backed_only_by_one_group_is_listed_with_its_sources(self):
        from podcast_automate.research_evidence import single_group_findings
        rows = single_group_findings(
            [self.finding("f_one", "claim", "src_a", "src_b")],
            self.assessments(src_a="Vendor Labs", src_b="Vendor Labs"))
        self.assertEqual(rows, [{"finding_id": "f_one", "research_group": "Vendor Labs",
                                 "source_ids": ["src_a", "src_b"], "unknown_group_source_ids": []}])

    def test_two_groups_are_not_reported(self):
        from podcast_automate.research_evidence import single_group_findings
        self.assertEqual(single_group_findings(
            [self.finding("f_one", "claim", "src_a", "src_b")],
            self.assessments(src_a="Vendor Labs", src_b="A university")), [])

    def test_an_unknown_group_is_reported_as_unknown_rather_than_independent(self):
        from podcast_automate.research_evidence import single_group_findings
        rows = single_group_findings([self.finding("f_one", "claim", "src_a", "src_b")],
                                     self.assessments(src_a="Vendor Labs", src_b=""))
        self.assertEqual(rows[0]["research_group"], "Vendor Labs")
        self.assertEqual(rows[0]["unknown_group_source_ids"], ["src_b"])
        nothing_known = single_group_findings([self.finding("f_one", "claim", "src_a")],
                                              self.assessments(src_a=""))
        self.assertIsNone(nothing_known[0]["research_group"])

    def test_definitions_and_limitations_are_not_effect_claims(self):
        from podcast_automate.research_evidence import single_group_findings
        for kind in ("definition", "limitation", "example"):
            with self.subTest(kind=kind):
                self.assertEqual(single_group_findings([self.finding("f_one", kind, "src_a")],
                                                       self.assessments(src_a="Vendor Labs")), [])

    def test_the_advisory_never_gates_and_reaches_the_quality_report(self):
        from podcast_automate.research_evidence import evidence_summary, single_group_findings
        from podcast_automate.research_review import SourceReview
        findings = [self.finding("f_one", "claim", "src_a")]
        review = SourceReview(issues=[], limitations=[], finding_support=[],
                              source_assessments=self.assessments(src_a="Vendor Labs"))
        summary = evidence_summary(findings, review)
        self.assertEqual(summary["single_group_findings"], single_group_findings(findings, review.source_assessments))
        self.assertTrue(summary["concentration"]["advisory_only"])


class PrerequisiteTests(unittest.TestCase):
    def tasks(self):
        return QuestionPlan(tasks=[{**task_value("task_synthesis", "synthesis"), "depends_on": ["task_definition"]},
                                   task_value(), task_value("task_unrelated")]).tasks

    def test_topological_order_and_invalid_graphs(self):
        self.assertLess([t.id for t in ordered_tasks(self.tasks())].index("task_definition"),
                        [t.id for t in ordered_tasks(self.tasks())].index("task_synthesis"))
        for deps in (["missing"], ["task_definition"], ["task_synthesis"]):
            tasks = self.tasks()
            tasks[1].depends_on = deps
            with self.subTest(deps=deps), self.assertRaises(AppError):
                ordered_tasks(tasks)

    def test_a_dependent_is_outdated_only_once_its_prerequisite_ended_with_another_answer(self):
        """Review 2026-12-23: every dependent was sent back as soon as its prerequisite reopened, before anyone knew
        whether that answer would change. Now it waits for the result, and only another answer outdates it."""
        tasks = self.tasks()
        old = {"summary": "Definition"}
        state = {"plan": {"tasks": [t.model_dump() for t in tasks]}, "tasks": {
            "task_definition": dict(status="verified", answer=old, reopenings=[]),
            "task_synthesis": dict(status="verified", answer={"summary": "S"}, reopenings=[],
                                   verification={"prerequisite_hashes": {"task_definition": digest(old)}}),
            "task_unrelated": dict(status="verified", answer={"summary": "U"}, reopenings=[], verification={})}}
        self.assertEqual(outdated_dependents(tasks, state), [])
        definition = state["tasks"]["task_definition"]
        for change, expected in ((dict(status="researching", answer=None), []),       # still at work
                                 (dict(status="blocked", answer=None), []),           # no result yet: the editor decides
                                 (dict(status="verified", answer=dict(old)), []),     # the same answer came back
                                 (dict(status="verified", answer={"summary": "Other"}), ["task_synthesis"]),
                                 (dict(status="blocked", answer=None, accepted_gap={"reason": "R"}), ["task_synthesis"])):
            with self.subTest(change=change):
                definition.update(change)
                self.assertEqual(outdated_dependents(tasks, state), expected)

    def test_scope_split_replaces_parent_dependency_with_all_children(self):
        tasks = self.tasks()
        review = QuestionScopeReview(decisions=[dict(task_id=t.id, reason="Fixture", parts=[] if t.id != "task_definition" else [
            dict(question=q, criterion_indices=[0], acceptance=[q], queries=["energy"], key_terms=["energy"])
            for q in ("Definition A", "Definition B")]) for t in tasks])
        plan, groups = scoped_plan(QuestionPlan(tasks=tasks), review)
        self.assertEqual(plan.tasks[0].depends_on, groups["task_definition"])


class EvidenceWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.QuestionResearchTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_verified_prerequisite_answer_and_hash_are_supplied(self):
        captured = []
        def hook(prompt, schema, data, kwargs):
            if schema is QuestionPlan:
                return QuestionPlan(tasks=[{**task_value("task_synthesis", "synthesis"), "depends_on": ["task_definition"]}, task_value()])
            if schema is ResearchDecision:
                captured.append((data["task"]["id"], data["prerequisite_answers"]))
        self.fixture.hook = hook
        engine = self.fixture.engine()
        engine.run(self.fixture.discovery, self.fixture.index)
        self.assertEqual([t for t, _ in captured], ["task_definition", "task_synthesis"])
        self.assertEqual(captured[1][1][0]["task_id"], "task_definition")
        self.assertEqual(engine.state["tasks"]["task_synthesis"]["verification"]["prerequisite_hashes"]["task_definition"],
                         digest(engine.state["tasks"]["task_definition"]["answer"]))

    def test_supported_uncertainty_is_a_complete_answer_not_operational_block(self):
        answer = answer_for(self.fixture.ref)
        answer.outcome, answer.limits = "supported_uncertainty", ["The fixture explicitly leaves this question unresolved."]
        answer.findings[0].claim_contract.relation = "uncertainty"
        task = QuestionPlan(tasks=[task_value()]).tasks[0]
        self.assertEqual(answer_errors(answer, task, SourceReader(self.fixture.index), {self.fixture.ref}), [])
        answer.limits = []
        self.assertTrue(answer_errors(answer, task, SourceReader(self.fixture.index), {self.fixture.ref}))

    def test_legacy_receipt_is_preserved_and_rechecked_without_redownloading(self):
        engine = self.fixture.engine()
        engine.run(self.fixture.discovery, self.fixture.index)
        state = read_value(engine.folder / "state.json")
        state.pop("evidence_version")
        row = state["tasks"]["task_definition"]
        for finding in row["answer"]["findings"]:
            finding.pop("claim_contract")
            finding.pop("supporting_contracts")
        row["verification"]["answer_hash"] = digest(row["answer"])
        save_value(engine.folder / "state.json", state)
        downloads, calls = self.fixture.download.call_count, len(self.fixture.calls)
        resumed = self.fixture.engine()
        resumed.run(self.fixture.discovery, self.fixture.index)
        self.assertTrue((engine.folder / "legacy_evidence_state.json").exists())
        self.assertGreater(len(self.fixture.calls), calls)
        self.assertEqual(self.fixture.download.call_count, downloads)
        self.assertEqual(resumed.state["tasks"]["task_definition"]["status"], "verified")
