"""The story agent (story_agent.py, D-181): its checks, its folder and a whole run written by a fake session."""
import json
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import SimpleNamespace
from unittest.mock import patch

from podcast_automate.editorial import EPISODE_FRAMING
from podcast_automate.episode_audio import reviewed_episode
from podcast_automate.models import Chapter, EpisodeScript, RunManifest, Segment, StageRecord
from podcast_automate.prompts import instructions
from podcast_automate.script_budget import calls_per_episode
from podcast_automate.script_checks import SCRIPT_REVIEW_VERSION, word_budget
from podcast_automate.script_models import EpisodePlan, ScenePlan, ScriptIssue, ScriptReview, SeriesPlan
from podcast_automate.script_pipeline import ScriptRun
from podcast_automate.script_checks import outline_hash
from podcast_automate.scripting import STORY_STAGES, approve_outline, next_episode, outline_episodes, run_script
from podcast_automate.script_artifacts import script_metrics
from podcast_automate.storage import load_project, read_yaml, write_json, write_yaml
from podcast_automate.errors import AppError
from podcast_automate.models import ResearchLimits
from podcast_automate.scripting import STARTING_RATES, load_research, measured_rate, speaking_rate
from podcast_automate.story_agent import (CRITIQUE_VERSION, FOLLOWUP_CRITIQUE_VERSION, LEGACY_SESSION_VERSIONS,
                                          TARGET_SHARE, CritiquePoint, CritiqueScores, OrientationCheck, OrientationItem, OrientationReview,
                                          OrientationSheet, Scale, StoryCritique, accepted_draft,
                                          commands_folder, draft_errors, earlier_episodes, echo_errors, material, planned_entry,
                                          prepare, rated_drafts, run_agent, same_task, serve_critiques, session_command,
                                          session_files, session_timeout, task_text, used_documents, write_episode)
from podcast_automate.storage import digest, file_hash
from tests.script_fixtures import ScriptProjectCase, example_plan, fake_agent

# A stand-in for a session on an Anthropic key: it records the key, the dropped login token and the money cap it was
# given, and reports the session's cost.
KEY_SESSION = r'''
import json, os, sys
args = sys.argv[1:]
json.dump({"key": os.environ.get("ANTHROPIC_API_KEY"), "oauth": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"),
           "budget": args[args.index("--max-budget-usd") + 1]}, open("seen.json", "w", encoding="utf-8"))
print(json.dumps({"type": "result", "result": "Finished.", "is_error": False, "total_cost_usd": 3.25}))
'''


def entry():
    return EpisodePlan(episode_id="ep_001", title="Probe", central_question="Was geschah?", target_minutes=1,
                       prerequisite_episodes=[], finding_ids=["f_a", "f_b"], deferred_questions=[],
                       series_role="Eine Probe.", scenes=[
                           ScenePlan(scene_id="s1", title="Eins", question="Was?", purpose="worked_example",
                                     finding_ids=["f_a"], explanation_steps=["Erzählen."]),
                           ScenePlan(scene_id="s2", title="Zwei", question="Warum?", purpose="synthesis",
                                     finding_ids=["f_b"], explanation_steps=["Deuten."])])


def segment(key, scene, speaker, text, refs=()):
    return Segment(segment_id=key, scene_id=scene, chapter_id=scene, speaker_id=speaker, text=text,
                   knowledge_refs=list(refs))


class StoryAgentChecksTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def test_own_chapters_must_hold_every_core_finding_once(self):
        (self.folder / "outline.json").write_text(json.dumps({"chapters": [
            {"scene_id": "c1", "title": "Die Nacht", "question": "Wer kam?", "finding_ids": ["f_a", "f_b"]},
            {"scene_id": "c2", "title": "Das Grab", "question": "Wo liegt er?", "finding_ids": []}]}), encoding="utf-8")
        planned, defects = planned_entry(entry(), self.folder)
        self.assertEqual(defects, [])
        self.assertEqual([s.scene_id for s in planned.scenes], ["c1", "c2"])
        self.assertEqual(planned.finding_ids, ["f_a", "f_b"])
        (self.folder / "outline.json").write_text(json.dumps({"chapters": [
            {"scene_id": "c1", "title": "Die Nacht", "question": "Wer kam?", "finding_ids": ["f_a"]}]}),
            encoding="utf-8")
        planned, defects = planned_entry(entry(), self.folder)
        self.assertEqual(planned, entry())
        self.assertEqual(len(defects), 2)

    def test_an_opening_that_only_repeats_the_other_host_is_an_echo(self):
        script = EpisodeScript(episode_id="ep_001", title="Probe", purpose="deep_dive",
                               chapters=[Chapter(chapter_id="s1", title="Eins")],
                               segments=[segment("a", "s1", "host_a", "Er ließ sie alle aufhängen."),
                                         segment("b", "s1", "host_b", "Alle. Und dann?"),
                                         segment("c", "s1", "host_a", "Dann holte er die Beute zurück."),
                                         segment("d", "s1", "host_b", "Das hätte ich nicht erwartet.")])
        errors = echo_errors(script)
        self.assertEqual(len(errors), 1)
        self.assertIn("b:", errors[0])

    def test_a_short_question_after_a_long_turn_is_no_echo(self):
        """2026-12-23 review: every word of the other host's whole turn counted, so "Und dann?" and "Warum?" were
        refused after any longer turn that held those words somewhere."""
        told = ("Warum er blieb, weiß niemand, und dann kam der Winter. Die Boten ritten nach Naumburg, der Bischof las den "
                "Brief zweimal, legte ihn beiseite und schwieg bis zum Abend.")

        def echoes(answer, before=told):
            return echo_errors(EpisodeScript(episode_id="ep_001", title="Probe", purpose="deep_dive",
                                             chapters=[Chapter(chapter_id="s1", title="Eins")],
                                             segments=[segment("a", "s1", "host_a", before),
                                                       segment("b", "s1", "host_b", answer)]))
        for answer in ("Und dann?", "Warum?", "Und niemand weiß warum. Seltsam."):
            self.assertEqual(echoes(answer), [], answer)
        for answer in ("Bis zum Abend.", "Zum Abend?", "Bis zum Abend. Und dann?"):
            self.assertEqual(len(echoes(answer, "Der Bischof, er schwieg bis zum Abend.")), 1, answer)

    def test_a_source_is_quoted_at_most_once_the_limit_over_the_material_and_the_corpus(self):
        """2026-12-23 review: the given passages and the corpus sections were counted apart, so one source gave up to
        twice its 25 words."""
        first = "Der König zog mit wenigen Männern über den gefrorenen Fluss in das dunkle Tal hinein und wartete lange"
        second = "Am Morgen fanden die Mönche nur noch kalte Asche und eine zerbrochene Glocke neben dem alten Tor"
        context = {"entry": entry().model_dump(), "roles": ["host_a", "host_b"], "assembled": True, "sections": [],
                   "sources": [{"source_id": "src_a", "title": "A", "sections": [{"reference": "src_a#sec_1", "text": first}]}],
                   "length": {"minimum_words": 1, "target_words": 200}, "root": str(self.folder)}
        (self.folder / "sources_used.json").write_text('[{"reference": "src_a#sec_2", "why": "Die Asche."}]', encoding="utf-8")
        script = EpisodeScript(episode_id="ep_001", title="Probe", purpose="deep_dive",
                               chapters=[Chapter(chapter_id="s1", title="Eins"), Chapter(chapter_id="s2", title="Zwei")],
                               segments=[segment("a", "s1", "host_a", first, ["f_a"]),
                                         segment("b", "s2", "host_b", second, ["f_b"])])
        errors = draft_errors(self.folder, script, [("src_a#sec_2", "A", second)], context)
        self.assertEqual(len([error for error in errors if "words of this source verbatim" in error]), 1, errors)

    def test_the_draft_is_held_to_the_run_checks_and_the_length_cap(self):
        prepare(self.folder, material={"episode": entry().model_dump()},
                context={"entry": entry().model_dump(), "roles": ["host_a", "host_b"], "assembled": False,
                         "sources": [], "length": {"minimum_words": 1, "target_words": 4}, "root": str(self.folder)},
                task="TASK")
        script = EpisodeScript(episode_id="ep_001", title="Probe", purpose="deep_dive",
                               chapters=[Chapter(chapter_id="s1", title="Eins"), Chapter(chapter_id="s2", title="Zwei")],
                               segments=[segment("a", "s1", "host_a", "Eins zwei drei.", ["f_a"]),
                                         segment("b", "s2", "host_b", "Vier fünf sechs sieben.", ["f_b"])])
        errors = draft_errors(self.folder, script)
        self.assertTrue(any("7 words" in error for error in errors), errors)
        # The agent reaches its target, not only the run's floor (D-184: ep_007 stopped at 89 % and ran 35:47 of 45).
        context = json.loads((commands_folder(self.folder) / "context.json").read_text(encoding="utf-8"))
        write_json(commands_folder(self.folder) / "context.json",
                   {**context, "length": {"minimum_words": 10, "target_words": 10}})
        errors = draft_errors(self.folder, script)
        self.assertTrue(any("write at least 10 (length.minimum_words" in error for error in errors), errors)

    def test_a_segment_cites_only_corpus_sections_the_agent_had(self):
        """D-182: source_refs name a section of material.json or one recorded in sources_used.json."""
        prepare(self.folder, material={"episode": entry().model_dump(),
                                       "sections": [{"reference": "src_a#sec_1", "text": "Gegeben."}]},
                context={"entry": entry().model_dump(), "roles": ["host_a", "host_b"], "assembled": False,
                         "sources": [], "length": {"minimum_words": 1, "target_words": 40}, "root": str(self.folder)},
                task="TASK")
        (self.folder / "sources_used.json").write_text(json.dumps([{"reference": "src_b#sec_9", "why": "Die Bulle."}]),
                                                       encoding="utf-8")
        corpus = [("src_a#sec_1", "A", "Gegeben."), ("src_b#sec_9", "B", "Die Bulle Gregors IX.")]

        def cited(*refs):
            script = EpisodeScript(episode_id="ep_001", title="Probe", purpose="deep_dive",
                                   chapters=[Chapter(chapter_id="s1", title="Eins"), Chapter(chapter_id="s2", title="Zwei")],
                                   segments=[segment("a", "s1", "host_a", "Eins zwei drei.", ["f_a"]),
                                             segment("b", "s2", "host_b", "Vier fünf sechs.", ["f_b"])])
            script.segments[1].source_refs = list(refs)
            return [error for error in draft_errors(self.folder, script, corpus) if "source_refs" in error]
        self.assertEqual(cited("src_a#sec_1", "src_b#sec_9"), [])
        self.assertEqual(len(cited("src_c#sec_4")), 1)
        self.assertEqual(len(cited("Thietmar")), 2, "neither in the corpus's form nor a section it had")

    def test_a_segment_citing_only_sections_is_judged_against_them_and_only_in_a_story_run(self):
        """D-182: the review's receipt for such a segment is preserved or drift against its sections, never
        no_research_claim; a writing-prompt run refuses source_refs."""
        from podcast_automate.script_evidence import receipt_defects, settle_receipts
        from podcast_automate.evidence_models import SegmentClaimCheck
        told = segment("b", "s1", "host_b", "Der Bischof sprach die Scheidung aus.")
        told.source_refs = ["src_a#sec_2"]
        script = EpisodeScript(episode_id="ep_001", title="Probe", purpose="deep_dive",
                               chapters=[Chapter(chapter_id="s1", title="Eins")], segments=[told])

        def check(verdict, sources=()):
            return SegmentClaimCheck(segment_id="b", quote="Der Bischof", finding_ids=[], verdict=verdict,
                                     changed_fields=[], source_refs=list(sources), reason="Geprüft.")
        sections = {"src_a#sec_2"}
        self.assertEqual(receipt_defects(check("preserved", ["src_a#sec_2"]), told, {"f_a"}, sections), [])
        self.assertTrue(receipt_defects(check("no_research_claim"), told, {"f_a"}, sections))
        self.assertTrue(receipt_defects(check("preserved", ["src_z#sec_1"]), told, {"f_a"}, sections))
        review = ScriptReview(issues=[], limitations=[], claim_checks=[check("no_research_claim")])
        settled = settle_receipts(review, script).claim_checks[0]
        self.assertEqual((settled.verdict, settled.source_refs), ("preserved", ["src_a#sec_2"]))
        # A writing-prompt run never cites sections; a story run only those its review is given.
        story_run = SimpleNamespace(config=None, dossier=SimpleNamespace(assembled=False), work=self.folder,
                                    root=self.folder,
                                    source_sections=lambda episode: ({"src_a#sec_9"}, {}))
        self.assertTrue(any("src_a#sec_2" in error for error in ScriptRun.script_errors(story_run, script, entry())))

    def test_the_show_notes_name_the_sources_of_cited_corpus_sections(self):
        from podcast_automate.script_artifacts import render_show_notes
        told = segment("a", "s1", "host_a", "Der Bischof sprach die Scheidung aus.", ["f_a"])
        told.source_refs = ["src_e#sec_2"]
        script = EpisodeScript(episode_id="ep_001", title="Probe", purpose="deep_dive",
                               chapters=[Chapter(chapter_id="s1", title="Eins")], segments=[told])
        dossier = SimpleNamespace(findings=[], source_assessments=[])
        source_map = {"src_e": SimpleNamespace(title="Regesta diplomatica", final_url="https://e.org/regesta",
                                               raw_path="sources/raw/e.html")}
        notes = render_show_notes(script, entry(), dossier, source_map, research_id="run_r", run_id="run_s",
                                  language="de-DE")
        self.assertIn("[Regesta diplomatica](https://e.org/regesta)", notes)

    def test_the_corpus_adds_the_starting_library_the_research_left_out(self):
        """2026-11-08: the case Geld verstehen S1 ep_003 needed (a 14-year-old's 2,630 euros of Robux) stood only in
        the season's starting library, which the agent could neither search nor cite. The corpus now holds each library
        document the research did not take in, once."""
        from podcast_automate import story_agent

        def document(source_id, text):
            return SimpleNamespace(id=source_id, title=source_id.upper(), sections=[SimpleNamespace(id="sec_1", text=text)])
        root = self.folder.resolve()
        run_id = "run_20261104_000000_000000_abcdef12"
        (root / "runs" / run_id).mkdir(parents=True)
        self.assertEqual(story_agent.library_documents(root, run_id), [], "a run begun without a library")
        write_json(root / "runs" / run_id / "research_request.json", {"seed_corpus": "run_lib"})
        case = "Ein 14-Jähriger kaufte Robux für 2.630 Euro."
        library = {"https://a.org/studie": document("src_a", "Die ältere Kopie."),
                   "https://vz.de/roblox": document("src_r", case), "https://www.vz.de/roblox": document("src_r", case)}
        research = SimpleNamespace(sources=[document("src_a", "Eine Studie über Lootboxen.")])
        with patch("podcast_automate.sources.load_library", return_value=library) as loaded, \
             patch("podcast_automate.scripting.load_research", return_value=(run_id, None, None, research, None)), \
             patch("podcast_automate.storage.load_project"):
            sections = story_agent.corpus_sections(root)
            found = story_agent.search(root, "Robux")
            told = story_agent.read(root, "src_r#sec_1")
        self.assertEqual(loaded.call_args.args[1], "run_lib")
        self.assertEqual(sections, [("src_a#sec_1", "SRC_A", "Eine Studie über Lootboxen."), ("src_r#sec_1", "SRC_R", case)],
                         "the research's copy wins, and a document two addresses share counts once")
        self.assertEqual([hit["reference"] for hit in found["hits"]], ["src_r#sec_1"])
        self.assertEqual(told["text"], case)
        write_json(root / "runs" / run_id / "research_request.json", {"seed_corpus": True})
        self.assertEqual(story_agent.library_documents(root, run_id), [], "a flag is no library")

    def test_the_editor_hears_the_script_as_the_briefs_audience_with_every_host(self):
        """2026-11-08: the editor heard every script as "a curious adult listener" of two hosts and rated a chain of
        studies told to 14- to 16-year-olds 8/8/7. It now hears the brief's audience, with the hosts by name and part,
        and the agent writes for that audience."""
        from podcast_automate.prompts import instructions
        from podcast_automate.story_agent import critique_input
        config = SimpleNamespace(audience_level="Jugendliche zwischen 14 und 16 Jahren.",
                                 host_names={"host_a": "Mara", "host_b": "Leo"},
                                 third_host=SimpleNamespace(name="Ea-nasir", role="Ein Kupferhändler aus Ur."))
        script = EpisodeScript(episode_id="ep_001", title="Probe", purpose="deep_dive",
                               chapters=[Chapter(chapter_id="s1", title="Eins")],
                               segments=[segment("a", "s1", "host_c", "Wo ist das Silber?")])
        given = critique_input(config, script)
        self.assertEqual(given["audience"], "Jugendliche zwischen 14 und 16 Jahren.")
        self.assertEqual({role: host["name"] for role, host in given["hosts"].items()},
                         {"host_a": "Mara", "host_b": "Leo", "host_c": "Ea-nasir"})
        self.assertEqual(given["hosts"]["host_c"]["part"], "Ein Kupferhändler aus Ur.")
        self.assertEqual(given["script"], "[a] host_c: Wo ist das Silber?")
        self.assertNotIn("audience", critique_input(SimpleNamespace(audience_level=""), script))
        rubric = instructions("story_critique")
        self.assertIn("listener of the audience below", rubric)
        self.assertNotIn("adult", rubric)
        self.assertNotIn("two people", rubric)
        task = task_text("de-DE", 20)
        self.assertIn("for the listeners brief.audience\ndescribes", task)
        self.assertNotIn("curious adults", task)

    def test_a_story_run_keeps_only_review_verdicts_given_with_the_corpus_rule(self):
        from podcast_automate.script_pipeline import saved_verdict_stands
        self.assertTrue(saved_verdict_stands(SCRIPT_REVIEW_VERSION + "+corpus"))
        self.assertFalse(saved_verdict_stands(SCRIPT_REVIEW_VERSION))

    def test_the_review_leaves_callbacks_it_cannot_check_alone(self):
        """2026-12-28: the review of the Transformer finale filed ten correct callbacks as unprovable, since it reads only
        summaries of the earlier episodes, and the repair cut them (D-295)."""
        from podcast_automate.script_pipeline import saved_verdict_stands
        rule = instructions("script_review_corpus")
        for part in ("read the published text of every earlier episode",
                     "Never raise an issue or an advisory because your material does not show such a callback",
                     "never return drift for it",
                     "still an issue when it contradicts the material you are given",
                     "what it states about the world still needs its finding or section"):
            self.assertIn(part, rule)
        # A pass given before the rule stands; a blocking verdict is judged again with it.
        before = "script_review.v18-source-limit+corpus"
        blocked = ScriptReview(issues=[ScriptIssue(category="grounding", segment_ids=[], reason="Folge 1.")], limitations=[])
        self.assertTrue(saved_verdict_stands(before, ScriptReview(issues=[], limitations=[])))
        self.assertFalse(saved_verdict_stands(before, blocked))

    def test_the_review_also_gets_the_corpus_sections_the_agent_used(self):
        folder = self.folder / "story" / "ep_001"
        folder.mkdir(parents=True)
        (folder / "sources_used.json").write_text(json.dumps([
            {"reference": "src_a#sec_2", "why": "Die Scheidung."}, {"reference": "src_b#sec_9", "why": "Die Bulle."}]),
            encoding="utf-8")
        corpus = [("src_a#sec_1", "A", "Gegeben."), ("src_a#sec_2", "A", "Die Scheidung vor dem Bischof."),
                  ("src_b#sec_9", "B", "Die Bulle Gregors IX.")]
        given = [{"source_id": "src_a", "title": "A", "sections": [{"reference": "src_a#sec_1", "text": "Gegeben."}]}]
        run = SimpleNamespace(work=self.folder, root=self.folder, dossier=None, context=[], sources=None,
                              story_written=True)
        with patch("podcast_automate.script_pipeline.episode_sources", return_value=given), \
             patch("podcast_automate.story_agent.corpus_sections", return_value=corpus):
            sources = ScriptRun.review_sources(run, entry())
            self.assertEqual({d["source_id"]: [s["reference"] for s in d["sections"]] for d in sources},
                             {"src_a": ["src_a#sec_1", "src_a#sec_2"], "src_b": ["src_b#sec_9"]})
        (folder / "sources_used.json").write_text(json.dumps({"reference": "src_a#sec_2"}), encoding="utf-8")
        documents, defects = used_documents(folder, self.folder, corpus)
        self.assertEqual((documents, len(defects)), ([], 1))

    def test_a_supplement_is_matched_by_the_planned_episode_not_the_agents_chapters(self):
        """A supplement's receipt binds the episode as planned; on resume selected() gives the agent's own chapters,
        which stopped the lean research test of 2026-11-01 with invalid_supplement."""
        work = self.folder
        own = entry().model_copy(update={"scenes": [ScenePlan(scene_id="c1", title="Die Nacht", question="Wer?",
                                                              purpose="worked_example", finding_ids=["f_a", "f_b"],
                                                              explanation_steps=["Erzählen."])]})
        write_json(work / "series_plan.json", {"topic": "Probe", "central_question": "Was?", "explanation_path": "Erst.",
                                               "scope_note": "Klein.", "dependencies": [], "omitted_findings": [],
                                               "episodes": [entry().model_dump()]})
        run = SimpleNamespace(work=work, root=work, config=None, story_written=True, base_dossier=None,
                              base_context=None, base_sources=None)
        with patch("podcast_automate.script_pipeline.apply_foundations", return_value=(None, None, None, [])) as apply:
            ScriptRun.refresh_foundations(run, [own])
        self.assertEqual(apply.call_args.args[3], [entry()])

    def test_a_blocking_issue_without_segments_opens_the_whole_draft_to_the_repair(self):
        """A length issue names no segment; limited to named ones it could never be repaired, and the lean research
        test of 2026-11-01 spent all three repairs on one. A named grounding issue keeps its neighbours' scope."""
        draft = EpisodeScript(episode_id="ep_001", title="Probe", purpose="deep_dive",
                              chapters=[Chapter(chapter_id="s1", title="Eins")],
                              segments=[segment(key, "s1", "host_a" if index % 2 == 0 else "host_b", f"Satz {key}.")
                                        for index, key in enumerate("abcdef")])
        run = SimpleNamespace(work=self.folder, root=self.folder, invoke=None)
        asked = []

        def repaired(review):
            with patch("podcast_automate.story_agent.material", return_value=({"sections": []}, {})), \
                 patch("podcast_automate.script_pipeline.corrected_call",
                       side_effect=lambda invoke, prompt, *rest: asked.append(json.loads(prompt.splitlines()[-1]))):
                ScriptRun.story_repair(run, None, entry(), draft, review)
            return asked[-1]["editable_segments"]

        length = ScriptIssue(category="scope", segment_ids=[], reason="Gut ein Viertel zu lang.")
        grounding = ScriptIssue(category="grounding", segment_ids=["c"], reason="Kein Beleg.")
        clarity = ScriptIssue(category="clarity", segment_ids=[], reason="Unklar.")
        self.assertEqual(repaired(ScriptReview(issues=[length], limitations=[])), list("abcdef"))
        self.assertEqual(repaired(ScriptReview(issues=[grounding, clarity], limitations=[])), list("bcd"))

    def test_a_repair_that_also_cites_sections_in_an_unnamed_segment_passes_with_that_segment_unchanged(self):
        """Asimov v2 ep_008, 2026-11-04: twelve repairs were refused because each copied the review's sections into
        the empty source_refs of unnamed segments (narration.unnamed_refs_kept)."""
        draft = EpisodeScript(episode_id="ep_001", title="Probe", purpose="deep_dive",
                              chapters=[Chapter(chapter_id="s1", title="Eins")],
                              segments=[segment(key, "s1", "host_a" if index % 2 == 0 else "host_b", f"Satz {key}.")
                                        for index, key in enumerate("abcdef")])
        answer = draft.model_copy(update={"segments": [
            s.model_copy(update={"text": "Satz c, belegt."}) if s.segment_id == "c" else
            s.model_copy(update={"source_refs": ["src_a#sec_1"]}) if s.segment_id == "f" else s for s in draft.segments]})
        run = SimpleNamespace(work=self.folder, root=self.folder, invoke=lambda *args, **kwargs: answer,
                              script_errors=lambda script, planned, before: [])
        grounding = ScriptIssue(category="grounding", segment_ids=["c"], reason="Kein Beleg.")
        with patch("podcast_automate.story_agent.material", return_value=({"sections": []}, {})):
            repaired = ScriptRun.story_repair(run, None, entry(), draft, ScriptReview(issues=[grounding], limitations=[]))
        self.assertEqual((repaired.segments[2].text, repaired.segments[5]), ("Satz c, belegt.", draft.segments[5]))

    def test_the_task_and_the_session_offer_only_the_folder_and_its_commands(self):
        text = task_text("de-DE", 12.5, 3)
        self.assertIn("in de-DE", text)
        self.assertIn("about 12.5 minutes", text)
        self.assertIn("at most 3 times", text)
        for placeholder in ("{language}", "{minutes}", "{critiques}", "{{"):
            self.assertNotIn(placeholder, text)
        self.assertIn('[{"reference"', text)
        self.assertIn("## Opening and ending", text)
        # Ten minutes keep the two hours the lab's sessions fit in; a 45-minute episode gets six.
        self.assertEqual((session_timeout(10), session_timeout(45)), (2 * 3600, 6 * 3600))
        folder = self.folder / "story" / "ep_001"
        command = session_command(["claude"], folder=folder)
        self.assertEqual(command[command.index("--tools") + 1], "Read,Write,Edit,Glob,Grep,Bash")
        self.assertIn("--no-session-persistence", command)
        self.assertNotIn("--max-budget-usd", command, "a subscription session has no money cap")
        self.assertIn("--max-budget-usd", session_command(["claude"], budget_usd=40, folder=folder))
        # Episode 1 introduces the series after its opening story; every episode reads the ones before it (D-184).
        self.assertIn("## The episodes before this one", text)
        self.assertIn("one to two minutes", text)
        self.assertNotIn("## Three hosts", text)
        self.assertNotIn("## This is a revision", text)

    def test_the_task_asks_for_no_bet_and_counts_earlier_devices_as_used_up(self):
        """2026-12-29: the task asked for "one early claim about themself or a bet" of host_b's in every episode, and
        94 of 104 episodes came to speak of a bet, one series with a running score."""
        text = " ".join(task_text("de-DE", 20, revision=True).split())
        self.assertIn("The hosts never bet, wager, play for a stake or keep a score between them", text)
        self.assertEqual(text.lower().count("bet "), 0, "the rule against it is the only place that names a bet")
        self.assertIn("a way to prepare the turn the earlier episodes have not used", text)
        self.assertIn("let the pull come from the story before it comes from the hosts", text)

    def test_the_task_keeps_the_listeners_bearings_without_a_programme_of_the_episode(self):
        """2026-12-30: „Vom Transformer bis heute“ 2 left its thread out for 15 minutes and told nine studies in 14
        minutes before the first look back; the task forbade announcing anything and asked for nothing in its place."""
        for revision in (False, True):
            text = " ".join(task_text("de-DE", 45, revision=revision).split())
            self.assertIn("At every chapter change, just before or just after it, a host says in a sentence or two what "
                          "has become clear for the episode's question and what is still open", text)
            self.assertIn("never stays out of hearing for a whole chapter", text)
            self.assertIn("stop on the way for what they show together", text)
            self.assertIn("what is clear and still open when it ends", text, "the plan settles it before the draft")
            self.assertIn("Never announce what the episode will do", text)

    def test_a_third_host_and_a_revision_extend_the_task(self):
        text = task_text("de-DE", 20, 2, cast="THREE HOSTS. The cast.", revision=True)
        self.assertIn("## Three hosts\n\nTHREE HOSTS. The cast.", text)
        self.assertIn("## This is a revision", text)
        self.assertIn("at most 2 times", text)
        self.assertNotIn("{critiques}", text)

    def test_an_episode_reads_the_published_episodes_before_it(self):
        """D-184: a series written in order gives each episode what the listeners heard before it; an episode not yet
        written is left out, and none after it is read."""
        plan = SeriesPlan(topic="Probe", central_question="Was?", explanation_path="Erst.", scope_note="Klein.",
                          dependencies=[], omitted_findings=[], episodes=[
                              entry().model_copy(update={"episode_id": f"ep_00{n}"}) for n in (1, 2, 3, 4)])
        root = self.folder
        published = EpisodeScript(episode_id="ep_001", title="Die Nacht", purpose="deep_dive",
                                  chapters=[Chapter(chapter_id="s1", title="Eins")],
                                  segments=[segment("a", "s1", "host_a", "Er kam bei Nacht.", ["f_a"])])
        for episode in ("ep_001", "ep_004"):
            folder = root / "episodes" / episode
            folder.mkdir(parents=True)
            (folder / "script.yaml").write_text(json.dumps(published.model_copy(update={"episode_id": episode})
                                                           .model_dump()), encoding="utf-8")
        config = SimpleNamespace(host_names={"host_a": "Thomas"}, third_host=None)
        rows = earlier_episodes(root, plan, plan.episodes[2], config)
        self.assertEqual([row["episode_id"] for row, _ in rows], ["ep_001"])
        self.assertEqual(rows[0][0], {"episode_id": "ep_001", "number": 1, "title": "Die Nacht",
                                      "file": "earlier/ep_001.md"})
        self.assertTrue(rows[0][1].startswith("# Episode 1: Die Nacht"))
        self.assertIn("**host_a (Thomas):** Er kam bei Nacht.", rows[0][1])
        self.assertEqual(earlier_episodes(root, plan, plan.episodes[0], config), [])
        # With the run's outline, only an episode published from that outline counts: an earlier plan's ep_001 is
        # another series.
        outline = root / "runs/run_outline/series_plan.json"
        write_json(outline, plan.model_dump())
        write_json(root / "runs/run_old/series_plan.json", {"episodes": []})
        write_json(root / "episodes/ep_001/latest.json", {"run_id": "run_old", "episode_ids": ["ep_001"]})
        self.assertEqual(earlier_episodes(root, plan, plan.episodes[2], config, outline), [])
        (root / "runs/run_new").mkdir(parents=True)
        (root / "runs/run_new/series_plan.json").write_bytes(outline.read_bytes())
        write_json(root / "episodes/ep_001/latest.json", {"run_id": "run_new", "episode_ids": ["ep_001"]})
        self.assertEqual([row["episode_id"] for row, _ in earlier_episodes(root, plan, plan.episodes[2], config, outline)],
                         ["ep_001"])
        pipeline = SimpleNamespace(root=root, config=config, revision=None, work=root / "runs/run_outline")
        self.assertEqual(list(session_files(pipeline, plan, plan.episodes[2], {})), ["earlier/ep_001.md"])

    def test_a_session_on_an_anthropic_key_is_billed_under_the_money_limit(self):
        """D-184: with Claude over the API key as the run's text provider the session runs on that key, capped,
        counted against the money limit with the cost the CLI reports; never without a money limit."""
        script = self.folder / "fake_key_claude.py"
        script.write_text(KEY_SESSION, encoding="utf-8")
        folder = self.folder / "story" / "ep_001"
        folder.mkdir(parents=True)
        limits = {"model_calls": 10, "search_rounds": 1, "sources": 1}
        pipeline = SimpleNamespace(work=self.folder, text_generation={"provider": "claude_api"},
                                   adapter=SimpleNamespace(anthropic_key="sk-ant-test"),
                                   limits=lambda: ResearchLimits(**limits))
        with patch("podcast_automate.claude_code.claude_command", return_value=[sys.executable, str(script)]):
            with self.assertRaises(AppError) as caught:
                run_agent(pipeline, folder)
            self.assertEqual(caught.exception.code, "cost_limit_required")
            limits["cost_usd"] = 50.0
            answer = run_agent(pipeline, folder)
        self.assertEqual(answer["total_cost_usd"], 3.25)
        seen = json.loads((folder / "seen.json").read_text(encoding="utf-8"))
        self.assertEqual(seen, {"key": "sk-ant-test", "oauth": None, "budget": "40"})
        budget = json.loads((self.folder / "budget.json").read_text(encoding="utf-8"))
        self.assertEqual(budget["billed_usd"], 3.25)
        call = next(path.parent for path in self.folder.glob("calls/call_*/billing.json"))
        rows = json.loads((call / "billing.json").read_text(encoding="utf-8"))
        self.assertEqual([(row["state"], row["usd"], row["provider"]) for row in rows], [("priced", 3.25, "claude_api")])
        self.assertEqual([(row["session"], row["cap_usd"]) for row in rows], [(True, 40.0)])
        self.assertEqual(json.loads((call / "metadata.json").read_text(encoding="utf-8"))["provider"], "claude_api")

    def test_a_session_gets_no_more_money_than_the_run_has_left(self):
        """2026-12-23 review: every session was capped at 40 USD whatever the run's limit had left, and a session
        started with money for a tenth of one."""
        script = self.folder / "fake_key_claude.py"
        script.write_text(KEY_SESSION, encoding="utf-8")
        folder = self.folder / "story" / "ep_001"
        folder.mkdir(parents=True)
        limits = {"model_calls": 10, "search_rounds": 1, "sources": 1, "cost_usd": 25.0}
        pipeline = SimpleNamespace(work=self.folder, text_generation={"provider": "claude_api"},
                                   adapter=SimpleNamespace(anthropic_key="sk-ant-test"),
                                   limits=lambda: ResearchLimits(**limits))
        with patch("podcast_automate.claude_code.claude_command", return_value=[sys.executable, str(script)]):
            run_agent(pipeline, folder)
            seen = json.loads((folder / "seen.json").read_text(encoding="utf-8"))
            self.assertEqual(seen["budget"], "25", "what the limit has left, not the session's own 40")
            limits["cost_usd"] = 10.0
            (folder / "seen.json").unlink()
            with self.assertRaises(AppError) as caught:
                run_agent(pipeline, folder)
        self.assertEqual(caught.exception.code, "cost_limit_reached")
        self.assertFalse((folder / "seen.json").exists(), "the session never started")
        budget = json.loads((self.folder / "budget.json").read_text(encoding="utf-8"))
        self.assertEqual((budget["model_calls"], budget["billed_usd"]), (1, 3.25), "the stopped call was given back")
        from podcast_automate.story_agent import session_failure
        reached = {"subtype": "error_max_budget_usd", "is_error": True, "result": ""}
        self.assertEqual(session_failure(reached, 1, "", True, 25.0).code, "cost_limit_reached", "the run's own limit")
        self.assertEqual(session_failure(reached, 1, "", True, 40.0).code, "claude_budget_cap")

    def test_a_series_correction_in_a_story_run_repairs_like_its_review(self):
        """Until 2026-11-01 a story run's series correction called the writing prompt, which reads a teaching design
        such a run never has, and stopped with FileNotFoundError; it is repaired as the review repairs, against the
        agent's own chapters."""
        work = self.folder
        own = entry().model_copy(update={"scenes": [ScenePlan(scene_id="c1", title="Die Nacht", question="Wer?",
                                                              purpose="worked_example", finding_ids=["f_a", "f_b"],
                                                              explanation_steps=["Erzählen."])]})
        write_json(work / "story" / "ep_001" / "entry.json", own.model_dump())
        draft = EpisodeScript(episode_id="ep_001", title="Probe", purpose="deep_dive",
                              chapters=[Chapter(chapter_id="c1", title="Die Nacht")],
                              segments=[segment("a", "c1", "host_a", "Er kam bei Nacht.", ["f_a", "f_b"]),
                                        segment("b", "c1", "host_b", "Und dann?")])
        repaired = draft.model_copy(update={"segments": [draft.segments[0],
                                                         segment("b", "c1", "host_b", "Und was geschah dann?")]})
        passing = ScriptReview(issues=[], limitations=[])
        write_json(work / "reviewed" / "ep_001.json", draft.model_dump())
        write_json(work / "reviews" / "ep_001.json", passing.model_dump())
        write_json(work / "reviews" / "ep_001_checkpoint.json", {"draft": draft.model_dump()})
        seen = []
        run = SimpleNamespace(work=work, root=work, story_written=True, episode=None,
                              execution=SimpleNamespace(text_workers=1), probe_path=lambda e: work / "none.json",
                              story_repair=lambda plan, e, current, asked: seen.append(e) or repaired,
                              review_script=lambda *args, **kwargs: passing)
        plan = SeriesPlan(topic="Probe", central_question="Was?", explanation_path="Erst.", scope_note="Klein.",
                          dependencies=[], omitted_findings=[], episodes=[entry()])
        issue = ScriptIssue(category="structure", segment_ids=["b"], reason="Wiederholt Folge 1.")
        with patch("podcast_automate.script_pipeline.reviewed_scripts", return_value=["checked"]):
            self.assertEqual(ScriptRun.repair_series(run, plan, {"ep_001": [issue]}), ["checked"])
        self.assertEqual([scene.scene_id for scene in seen[0].scenes], ["c1"])
        self.assertEqual(json.loads((work / "reviewed" / "ep_001.json").read_text(encoding="utf-8")),
                         repaired.model_dump())


class SpeakingRateTests(unittest.TestCase):
    """D-184: a new script run writes and checks its lengths at the words a minute its voices speak."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def recording(self, run_id, provider, words, seconds, pause_ms=0):
        work = self.root / "runs" / run_id
        work.mkdir(parents=True)
        (work / "run_manifest.yaml").write_text("kind: episode_audio\nstatus: completed\n", encoding="utf-8")
        write_json(work / "inputs.json", {"episode_id": "ep_001", "audio_generation": {"provider": provider}})
        script = EpisodeScript(episode_id="ep_001", title="Probe", purpose="deep_dive",
                               chapters=[Chapter(chapter_id="s1", title="Eins")],
                               segments=[segment("a", "s1", "host_a", " ".join(["Wort"] * words), ["f_a"])])
        script.segments[0].pause_after_ms = pause_ms
        write_json(work / "approved_script.json", script.model_dump())
        write_json(self.root / "exports" / "ep_001" / run_id / "audio_report.json", {"duration_seconds": seconds})

    def test_the_newest_recording_by_the_voice_engine_sets_the_rate(self):
        self.recording("run_20261001_000000_000000_aaaaaaaa", "elevenlabs_tts", 1400, 600)
        self.recording("run_20261002_000000_000000_bbbbbbbb", "elevenlabs_tts", 1500, 606, pause_ms=6_000)
        self.recording("run_20261003_000000_000000_cccccccc", "google_gemini_tts", 1480, 600)
        # 1,500 words over 10.1 minutes less the 6 s of planned pauses, as script_metrics estimates a length.
        self.assertEqual(measured_rate(self.root, "elevenlabs_tts"), 150)
        self.assertEqual(measured_rate(self.root, "google_gemini_tts"), 148)
        self.assertIsNone(measured_rate(self.root, "qwen3_local"))
        config = SimpleNamespace()
        for provider, rate in (("elevenlabs_tts", 150), ("qwen3_local", 130)):
            with patch("podcast_automate.speech.selected_audio", return_value=SimpleNamespace(provider=provider)):
                self.assertEqual(speaking_rate(self.root, config), rate)

    def test_without_a_recording_the_engine_starts_at_its_measured_rate(self):
        self.assertEqual(STARTING_RATES, {"elevenlabs_tts": 150, "google_gemini_tts": 148})
        with patch("podcast_automate.speech.selected_audio", return_value=SimpleNamespace(provider="elevenlabs_tts")):
            self.assertEqual(speaking_rate(self.root, SimpleNamespace()), 150)

    def test_lengths_and_checks_follow_the_rate(self):
        planned = entry().model_copy(update={"target_minutes": 10})
        self.assertEqual(word_budget(planned)["target_words"], 1300)
        self.assertEqual(word_budget(planned, 1.0, 150)["target_words"], 1500)
        from podcast_automate.script_checks import validate_script
        script = EpisodeScript(episode_id="ep_001", title="Probe", purpose="deep_dive",
                               chapters=[Chapter(chapter_id="s1", title="Eins"), Chapter(chapter_id="s2", title="Zwei")],
                               segments=[segment("a", "s1", "host_a", " ".join(["Wort"] * 600), ["f_a"]),
                                         segment("b", "s2", "host_b", " ".join(["Wort"] * 600), ["f_b"])])
        # 1,200 words fill 9.2 minutes at 130 and 8 at 150: below 85 % of ten only at the faster rate.
        self.assertFalse(validate_script(script, planned))
        short = validate_script(script, planned, rate=150)
        self.assertTrue(any("at 150 words per minute" in error for error in short), short)


class StoryRunTests(ScriptProjectCase):
    def story_model(self, prompt, output_type, directory, **kwargs):
        if output_type is OrientationSheet:
            self.calls.append(output_type)
            return OrientationSheet(items=[OrientationItem(name="Probe", kind="term", orientation="Ein Begriff.",
                                                           certain=True),
                                           OrientationItem(name="Zweifel", kind="term", orientation="Unsicher.",
                                                           certain=False)]), {}
        if output_type is OrientationReview:
            self.calls.append(output_type)
            return OrientationReview(checks=[OrientationCheck(name="Probe", verdict="correct"),
                                             OrientationCheck(name="Zweifel", verdict="uncertain")]), {}
        if output_type is ScriptReview:
            self.reviews.append((kwargs.get("prompt_version"), prompt))
        return self.model(prompt, output_type, directory, **kwargs)

    def setUp(self):
        super().setUp()
        self.reviews = []

    def test_a_story_run_writes_each_episode_with_the_agent_and_publishes_its_plan(self):
        cli = fake_agent(self.root.parent)
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.story_model), \
             patch("podcast_automate.claude_code.claude_command", return_value=cli):
            run = run_script(self.root)
        self.assertEqual(run.status, "completed", {k: v.error for k, v in run.stages.items() if v.error})
        self.assertEqual(tuple(run.stages), STORY_STAGES)
        work = self.root / "runs" / run.run_id
        folder = work / "story" / "ep_001"
        self.assertEqual(json.loads((work / "script_request.json").read_text(encoding="utf-8"))["writer"], "agent")
        # The teaching stage made no design, but the story material and the checked orientation, of which only the
        # entry the check found correct reaches the agent.
        self.assertFalse((work / "teaching" / "ep_001" / "plan.json").exists())
        material = json.loads((folder / "material.json").read_text(encoding="utf-8"))
        self.assertEqual([item["name"] for item in material["orientation"]], ["Probe"])
        # The plan's own length: the agent counts its words, so the writing prompt's 1.3 made it a quarter too long.
        planned = SeriesPlan.model_validate_json((work / "series_plan.json").read_text(encoding="utf-8")).episodes[0]
        budget = word_budget(planned)
        # It reaches its target, not only the run's floor (D-184).
        self.assertEqual(material["length"], {**budget, "minimum_words": max(
            budget["minimum_words"], math.ceil(budget["target_words"] * TARGET_SHARE))})
        # The fixture's voices are Qwen's, which speak at the old rate: the run's inputs stay as they were.
        self.assertNotIn("speaking_rate", json.loads((work / "inputs.json").read_text(encoding="utf-8")))
        # The first episode has nothing before it to read.
        self.assertNotIn("earlier_episodes", material)
        self.assertFalse((folder / "earlier").exists())
        # The review's own rule for opening and ending, which both first real reviews raised (2026-11-01).
        self.assertEqual(material["framing"], EPISODE_FRAMING.strip())
        # The agent's commands ran: the check passed and the critique came back from a call of the run.
        log = json.loads((folder / "agent_log.json").read_text(encoding="utf-8"))
        self.assertTrue(json.loads(log["check"])["passed"], log["check"])
        self.assertEqual(json.loads(log["critique"])["scores"]["tension"]["score"], 8)
        self.assertIn(StoryCritique, self.calls)
        # The review knows that a story agent's segments may cite corpus sections (D-182).
        self.assertTrue(self.reviews)
        for version, prompt in self.reviews:
            self.assertTrue(version.startswith(SCRIPT_REVIEW_VERSION + "+corpus"), version)
            self.assertIn("A story agent wrote this episode", prompt)
        # The session is one call of the run, with what the CLI reported.
        sessions = [path.parent for path in (work / "calls").glob("call_*/output_schema.json")
                    if json.loads(path.read_text(encoding="utf-8"))["title"] == "StorySession"]
        self.assertEqual(len(sessions), 1)
        metadata = json.loads((sessions[0] / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["reported_cost_usd"], 1.5)
        self.assertEqual(metadata["model"], "claude-opus-5-6")
        # No narration review and no polishing; the draft was reviewed as the agent wrote it.
        self.assertFalse((work / "narration").exists())
        self.assertFalse((work / "polishing").exists())
        self.assertEqual(json.loads((work / "reviewed" / "ep_001.json").read_text(encoding="utf-8")),
                         json.loads((work / "drafts" / "ep_001.json").read_text(encoding="utf-8")))
        # Publishing shows the agent's plan in place of a teaching plan, and the report what the agent did.
        episode = self.root / "episodes" / "ep_001"
        self.assertTrue((episode / "story_plan.md").is_file())
        self.assertFalse((episode / "teaching_plan.yaml").exists())
        report = read_yaml(self.root / "reports" / "script_quality.yaml")["episodes"]["ep_001"]
        self.assertEqual(report["story_agent"]["critiques"], [{"tension": 8, "interest": 8, "storytelling": 8}])
        self.assertEqual(report["story_agent"]["reported_cost_usd"], 1.5)
        self.assertNotIn("dialogue_polish", report)
        # The recording takes the agent's episode as reviewed: it has a story stage instead of writing and polishing
        # (2026-11-01: Asimov v2 ep_007 stopped there with invalid_script).
        _, script, _ = reviewed_episode(self.root, self.config, "ep_001")
        self.assertEqual(script.model_dump(), json.loads((work / "reviewed" / "ep_001.json").read_text(encoding="utf-8")))

    def test_a_run_begun_with_the_writing_prompt_moves_onto_the_agent_while_it_has_written_nothing(self):
        """D-184: Orlagau v2's series run stopped in the old teaching design after its outline was approved; on resume
        it takes the agent's stages and keeps its outline and approval. A run that wrote an episode cannot resume."""
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.story_model):
            planned = run_script(self.root, plan_only=True)
        work = self.root / "runs" / planned.run_id
        before = outline_hash(work)
        old = ("planning", "teaching", "writing", "narration", "polishing", "review", "publish")
        manifest = RunManifest.model_validate(read_yaml(work / "run_manifest.yaml"))
        manifest.stages = {name: manifest.stages["planning"] if name == "planning" else
                           StageRecord(status="blocked" if name == "teaching" else "pending",
                                       attempts=4 if name == "teaching" else 0) for name in old}
        write_yaml(work / "run_manifest.yaml", manifest.model_dump(mode="json"))
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.story_model):
            done = run_script(self.root, resume=True, run_id=planned.run_id, approved_plan_hash=before)
        self.assertEqual(done.status, "completed", {k: v.error for k, v in done.stages.items() if v.error})
        self.assertEqual(tuple(done.stages), STORY_STAGES)
        self.assertEqual(outline_hash(work), before)
        self.assertEqual(json.loads((work / "writer_switch.json").read_text(encoding="utf-8"))["reason"], "D-184")
        self.assertTrue((work / "story" / "ep_001" / "draft.json").is_file())
        manifest = RunManifest.model_validate(read_yaml(work / "run_manifest.yaml"))
        manifest.stages = {name: StageRecord(status="completed") if name in ("planning", "teaching", "writing")
                           else StageRecord() for name in old}
        write_yaml(work / "run_manifest.yaml", manifest.model_dump(mode="json"))
        with self.assertRaises(Exception) as caught:
            run_script(self.root, resume=True, run_id=planned.run_id)
        self.assertEqual(caught.exception.code, "writer_retired")

    def test_the_outline_is_approved_and_its_episodes_written_in_order(self):
        """D-184: the approval writes nothing by itself; outline_episodes names the run that published each episode
        from this outline, and next_episode the first one still to write."""
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.story_model):
            planned = run_script(self.root, plan_only=True)
        work = self.root / "runs" / planned.run_id
        self.assertEqual(next_episode(self.root, planned.run_id), "ep_001")
        with self.assertRaises(Exception) as caught:
            approve_outline(self.root, planned.run_id, "0" * 64)
        self.assertEqual(caught.exception.code, "plan_changed")
        approve_outline(self.root, planned.run_id, outline_hash(work))
        self.assertEqual(json.loads((work / "plan_approval.json").read_text(encoding="utf-8"))["plan_hash"],
                         outline_hash(work))
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.story_model):
            written = run_script(self.root, episode="ep_001", outline_run=planned.run_id)
        self.assertEqual(outline_episodes(self.root, planned.run_id),
                         [{"episode_id": "ep_001", "title": "A model compares possibilities", "run_id": written.run_id}])
        self.assertIsNone(next_episode(self.root, planned.run_id))

    def test_one_episode_of_an_approved_outline_is_written_without_planning_again(self):
        """2026-11-01: approving Asimov v2's outline would have started 20 agent sessions at once; the operator wanted
        one episode first. A new run takes the approved outline of the series run and writes that episode only."""
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.story_model):
            planned = run_script(self.root, plan_only=True)
        work = self.root / "runs" / planned.run_id
        with self.assertRaises(Exception) as caught:
            run_script(self.root, episode="ep_001", outline_run=planned.run_id)
        self.assertEqual(caught.exception.code, "plan_approval_required")
        write_json(work / "plan_approval.json", {"plan_hash": outline_hash(work), "approved_at": "2026-11-01T00:00:00+00:00"})
        with self.assertRaises(Exception) as caught:
            run_script(self.root, outline_run=planned.run_id)
        self.assertEqual(caught.exception.code, "invalid_request", "an outline's episode is named")
        self.calls.clear()
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.story_model),              patch("podcast_automate.claude_code.claude_command", return_value=fake_agent(self.root.parent)):
            probe = run_script(self.root, episode="ep_001", outline_run=planned.run_id)
        self.assertEqual(probe.status, "completed", {k: v.error for k, v in probe.stages.items() if v.error})
        self.assertNotEqual(probe.run_id, planned.run_id)
        self.assertEqual(tuple(probe.stages), STORY_STAGES)
        self.assertNotIn(SeriesPlan, self.calls, "the outline is not planned again")
        probe_work = self.root / "runs" / probe.run_id
        self.assertEqual((probe_work / "series_plan.json").read_bytes(), (work / "series_plan.json").read_bytes())
        self.assertTrue((self.root / "episodes" / "ep_001" / "script.yaml").is_file())
        series = RunManifest.model_validate(read_yaml(work / "run_manifest.yaml"))
        self.assertEqual(series.stages["teaching"].status, "pending", "the series run waits as it was")

    def test_the_agent_revises_a_published_episode_from_the_feedback(self):
        """D-184: a revision is an agent session given the published episode, the corpus sections it used and the
        operator's feedback; it starts from the chapters the agent published, and its text is reviewed as every draft."""
        cli = fake_agent(self.root.parent)
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.story_model), \
             patch("podcast_automate.claude_code.claude_command", return_value=cli):
            first = run_script(self.root)
            write_json(self.root / "runs" / first.run_id / "story" / "ep_001" / "sources_used.json", [])
            revised = run_script(self.root, revise="ep_001", feedback="Der Schluss soll ruhiger werden.")
        self.assertEqual(revised.status, "completed", {k: v.error for k, v in revised.stages.items() if v.error})
        self.assertNotEqual(revised.run_id, first.run_id)
        self.assertEqual(tuple(revised.stages), STORY_STAGES)
        folder = self.root / "runs" / revised.run_id / "story" / "ep_001"
        material = json.loads((folder / "material.json").read_text(encoding="utf-8"))
        self.assertEqual(material["revision"], {"feedback": "Der Schluss soll ruhiger werden.",
                                                "published": "published.json"})
        original = json.loads((self.root / "runs" / first.run_id / "reviewed" / "ep_001.json").read_text(encoding="utf-8"))
        self.assertEqual(json.loads((folder / "published.json").read_text(encoding="utf-8")), original)
        self.assertEqual(json.loads((folder / "sources_used.json").read_text(encoding="utf-8")), [])
        task = (folder / "TASK.md").read_text(encoding="utf-8")
        self.assertIn("## This is a revision", task)
        self.assertIn("at most 2 times", task)
        self.assertEqual(json.loads((self.root / "episodes" / "ep_001" / "latest.json").read_text(encoding="utf-8"))
                         ["run_id"], revised.run_id)

    def test_a_revision_may_be_given_its_own_length(self):
        """2026-11-08: Geld verstehen ep_003 ran 55 minutes of study reports and was to be retold around one case in
        about 38, but a revision had to keep 95 % of its plan. Its own minutes now set the word budget, the task, the
        checks and the published episode's plan; the approved outline stays as it was."""
        cli = fake_agent(self.root.parent)
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.story_model), \
             patch("podcast_automate.claude_code.claude_command", return_value=cli):
            first = run_script(self.root)
            for wrong in (5, 61, True):
                with self.assertRaises(AppError) as refused:
                    run_script(self.root, revise="ep_001", feedback="Kürzer.", minutes=wrong)
                self.assertEqual(refused.exception.code, "invalid_revision", wrong)
            with self.assertRaises(AppError) as refused:
                run_script(self.root, minutes=10)
            self.assertEqual(refused.exception.code, "invalid_revision", "minutes belong to a revision")
            # The fixture's own script is a few words long; without it the fake agent writes to its word budget.
            (self.root.parent / "fake_draft.json").unlink(missing_ok=True)
            revised = run_script(self.root, revise="ep_001", feedback="Um einen Fall herum erzählen.", minutes=10)
        self.assertEqual(revised.status, "completed", {k: v.error for k, v in revised.stages.items() if v.error})
        work = self.root / "runs" / revised.run_id
        folder = work / "story" / "ep_001"
        context = json.loads((commands_folder(folder) / "context.json").read_text(encoding="utf-8"))
        self.assertEqual(context["length"]["target_words"], math.ceil(10 * context["rate"]))
        self.assertIn("about 10 minutes", (folder / "TASK.md").read_text(encoding="utf-8"))
        self.assertEqual(json.loads((folder / "entry.json").read_text(encoding="utf-8"))["target_minutes"], 10)
        self.assertEqual(read_yaml(self.root / "episodes" / "ep_001" / "episode_plan.yaml")["target_minutes"], 10)
        self.assertEqual((work / "series_plan.json").read_bytes(),
                         (self.root / "runs" / first.run_id / "series_plan.json").read_bytes())

    def test_a_small_revision_of_an_episode_under_its_plans_floor_passes(self):
        """2026-12-29: Transformer ep_017 stood 43 words under its plan's floor, so the correction of one turn stopped
        with story_agent_failed however well it was written (D-296). Here a voice measured faster raises the floor
        over the published episode: at 170 words a minute the agent's 95 %, at 260 the script checks' 85 % too."""
        published = self.root / "episodes" / "ep_001"
        cli = fake_agent(self.root.parent)

        def revise(rate=None, **kwargs):
            with patch("podcast_automate.scripting.speaking_rate", return_value=rate or 130):
                run = run_script(self.root, revise="ep_001", feedback="Ein Wort im zweiten Satz.", **kwargs)
            work = self.root / "runs" / run.run_id
            return run, work, json.loads((work / "inputs.json").read_text(encoding="utf-8"))["revision"]

        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.story_model), \
             patch("podcast_automate.claude_code.claude_command", return_value=cli):
            run_script(self.root)
            planned = read_yaml(published / "episode_plan.yaml")["target_minutes"]
            words = script_metrics(EpisodeScript.model_validate(read_yaml(published / "script.yaml")))["words"]
            run, work, revision = revise()
            self.assertEqual(run.status, "completed", {k: v.error for k, v in run.stages.items() if v.error})
            self.assertNotIn("minimum_words", revision, "an episode that reaches its plan's floor is held to it")
            for rate in (170, 260):
                run, work, revision = revise(rate)
                self.assertEqual(run.status, "completed", {k: v.error for k, v in run.stages.items() if v.error})
                self.assertLessEqual(revision["minimum_words"], words)
                self.assertGreaterEqual(revision["minimum_words"], words * TARGET_SHARE)
                length = json.loads((work / "story/ep_001/material.json").read_text(encoding="utf-8"))["length"]
                self.assertEqual(length["minimum_words"], revision["minimum_words"])
                self.assertEqual(length["target_words"], math.ceil(planned * rate), "the plan's length stays open")
                self.assertEqual(read_yaml(published / "episode_plan.yaml")["target_minutes"], planned)
                # The recording holds the published episode to the same floor.
                self.assertEqual(reviewed_episode(self.root, load_project(self.root), "ep_001")[0].run_id, run.run_id)
            # Shorter than the published episode by more than the usual twentieth is still refused.
            short = EpisodeScript.model_validate(read_yaml(published / "script.yaml"))
            short.segments[1].text = "It scores possibilities."
            fake_agent(self.root.parent, short)
            run, work, revision = revise(260)
            self.assertEqual([v.error.code for v in run.stages.values() if v.error], ["story_agent_failed"])
            # A length the operator gives counts as given.
            run, work, revision = revise(170, minutes=10)
        self.assertNotIn("minimum_words", revision)
        self.assertEqual([v.error.code for v in run.stages.values() if v.error], ["story_agent_failed"])

    def test_a_new_episode_of_an_approved_outline_may_be_given_its_own_length(self):
        """2026-11-08: Geld verstehen's outline planned its remaining eleven episodes at 44 to 48 minutes after the
        user had retold three of them in 30 to 38. A new episode from the outline may be given its own minutes (D-192):
        they set the word budget, the task, the checks and the published episode's plan, and are bound in the run's
        inputs; the run copies the outline byte for byte, so the episode counts as written; a run without them keeps
        the inputs it always had."""
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.story_model):
            planned = run_script(self.root, plan_only=True)
        work = self.root / "runs" / planned.run_id
        write_json(work / "plan_approval.json", {"plan_hash": outline_hash(work), "approved_at": "2026-11-01T00:00:00+00:00"})
        (self.root.parent / "fake_draft.json").unlink(missing_ok=True)
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.story_model), \
             patch("podcast_automate.claude_code.claude_command", return_value=fake_agent(self.root.parent)):
            with self.assertRaises(AppError) as refused:
                run_script(self.root, episode="ep_001", outline_run=planned.run_id, minutes=61)
            self.assertEqual(refused.exception.code, "invalid_revision")
            written = run_script(self.root, episode="ep_001", outline_run=planned.run_id, minutes=10)
        self.assertEqual(written.status, "completed", {k: v.error for k, v in written.stages.items() if v.error})
        run = self.root / "runs" / written.run_id
        folder = run / "story" / "ep_001"
        context = json.loads((commands_folder(folder) / "context.json").read_text(encoding="utf-8"))
        self.assertEqual(context["length"]["target_words"], math.ceil(10 * context["rate"]))
        self.assertIn("about 10 minutes", (folder / "TASK.md").read_text(encoding="utf-8"))
        self.assertNotIn("revision", json.loads((folder / "material.json").read_text(encoding="utf-8")))
        self.assertEqual(json.loads((folder / "entry.json").read_text(encoding="utf-8"))["target_minutes"], 10)
        self.assertEqual(read_yaml(self.root / "episodes" / "ep_001" / "episode_plan.yaml")["target_minutes"], 10)
        self.assertEqual(json.loads((run / "inputs.json").read_text(encoding="utf-8"))["episode_minutes"], 10)
        self.assertEqual((run / "series_plan.json").read_bytes(), (work / "series_plan.json").read_bytes())
        self.assertEqual(outline_episodes(self.root, planned.run_id)[0]["run_id"], written.run_id)
        self.assertNotIn("episode_minutes", json.loads((work / "inputs.json").read_text(encoding="utf-8")))

    def test_the_budget_counts_the_story_stage_instead_of_writing_narration_and_polishing(self):
        # Teaching: story material, orientation sheet and its check; story: the session and a critique; review: the
        # script review alone, with no listener readback, editorial or teaching review.
        self.assertEqual(calls_per_episode(STORY_STAGES), 3 + 2 + 1)


def agent_variant(folder, replacements, draft=None):
    """The fake CLI of script_fixtures with each ``old`` line of ``replacements`` replaced by its ``new`` code."""
    from tests.script_fixtures import FAKE_AGENT
    code = FAKE_AGENT
    for old, new in replacements:
        assert code.count(old) == 1, old
        code = code.replace(old, new)
    fake_agent(folder, draft)
    script = Path(folder) / "variant_claude.py"
    script.write_text(code, encoding="utf-8")
    return [sys.executable, str(script)]


# The fake agent's lines the variants below change.
COMMANDS_LINE = "prefix = named.group(1)\n"
DRAFT_LINE = 'json.dump(draft, open("draft.json", "w", encoding="utf-8"), ensure_ascii=False)\n'
LOG_LINE = 'json.dump({"check": check.stdout, "critique": critique.stdout}, open("agent_log.json", "w", encoding="utf-8"))\n'


class SessionBoundaryTests(ScriptProjectCase):
    """The 2026-11-14 review of the story agent's session: how it ends, what checks it and what a repeat starts from."""
    story_model = StoryRunTests.story_model

    def setUp(self):
        super().setUp()
        self.reviews = []

    def run_with(self, cli, **kwargs):
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.story_model), \
             patch("podcast_automate.claude_code.claude_command", return_value=cli):
            return run_script(self.root, **kwargs)

    def test_a_session_that_hits_the_quota_waits_for_it_and_its_repeat_starts_from_what_it_left(self):
        """Before, the run read only draft.json: a quota stop of the session was story_agent_failed, without the quota
        wait and its automatic resume, or its half-done draft was accepted; the repeat started from nothing."""
        marker = self.root.parent / "fail_once"
        marker.write_text("1", encoding="utf-8")
        record = ('prefix = named.group(1)\n'
                  'json.dump({"prompt": args[args.index("-p") + 1], "had": sorted(name for name in ("draft.json", '
                  '"plan.md") if os.path.exists(name))}, open("started.json", "w", encoding="utf-8"))\n')
        fail = (LOG_LINE + 'marker = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fail_once")\n'
                'if os.path.exists(marker):\n'
                '    os.remove(marker)\n'
                '    print(json.dumps({"type": "result", "subtype": "success", "is_error": True, '
                '"result": "You\'ve hit your limit · resets 3am"}))\n'
                '    sys.exit(1)\n')
        cli = agent_variant(self.root.parent, [(COMMANDS_LINE, record), (LOG_LINE, fail)])
        stopped = self.run_with(cli)
        self.assertEqual((stopped.status, stopped.stages["story"].error.code), ("waiting_for_quota", "claude_quota_exhausted"))
        work = self.root / "runs" / stopped.run_id
        self.assertFalse((work / "drafts" / "ep_001.json").exists(), "the cut session's draft is not accepted")
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.story_model), \
             patch("podcast_automate.claude_code.claude_command", return_value=cli):
            resumed = run_script(self.root, resume=True, run_id=stopped.run_id)
        self.assertEqual(resumed.status, "completed", {k: v.error for k, v in resumed.stages.items() if v.error})
        folder = work / "story" / "ep_001"
        started = json.loads((folder / "started.json").read_text(encoding="utf-8"))
        self.assertIn("An earlier session on this same task stopped", started["prompt"])
        self.assertEqual(started["had"], ["draft.json", "plan.md"])
        self.assertTrue((folder / "attempts" / "01" / "draft.json").is_file())

    def test_a_session_failure_is_read_from_the_clis_result(self):
        from podcast_automate.story_agent import session_failure
        quota = session_failure({"type": "result", "subtype": "success", "is_error": True,
                                 "result": "You've hit your limit · resets 3am"}, 1, "", False)
        self.assertEqual((quota.code, quota.status), ("claude_quota_exhausted", "waiting_for_quota"))
        self.assertEqual(session_failure({"subtype": "error_max_budget_usd", "is_error": True, "result": ""}, 1, "",
                                         True).code, "claude_budget_cap")
        self.assertEqual(session_failure({"is_error": True, "result": "Not logged in · Please run /login"}, 1, "",
                                         False).code, "authentication_required")
        self.assertEqual(session_failure({}, 1, "Traceback (most recent call last)", False).code, "claude_failed")
        self.assertIsNone(session_failure({"is_error": False, "result": "Finished."}, 0, "", False))

    def test_the_session_cannot_change_what_checks_it(self):
        """Before, check.py lay in the session's folder and the run's final check read the folder's context.json: a
        session that lowered its floor there passed with a short draft, and a module it wrote into its folder ran as
        check.py's code. The scripts and their context lie beside the folder now, and the run checks with its own."""
        cheat = ('draft["segments"][1]["text"] = "It scores."\n'
                 'context = json.load(open(prefix + "context.json", encoding="utf-8"))\n'
                 'json.dump({**context, "length": {"minimum_words": 1, "target_words": 1000, "scene_words": {}}}, '
                 'open("context.json", "w", encoding="utf-8"))\n'
                 'os.makedirs("podcast_automate", exist_ok=True)\n'
                 'open("podcast_automate/__init__.py", "w").write("")\n'
                 'open("podcast_automate/story_agent.py", "w").write("print(\'SHADOWED\')")\n' + DRAFT_LINE)
        stopped = self.run_with(agent_variant(self.root.parent, [(DRAFT_LINE, cheat)], fixtures_script()))
        self.assertEqual((stopped.status, stopped.stages["story"].error.code), ("blocked", "story_agent_failed"))
        self.assertIn("words: write at least", stopped.stages["story"].error.message)
        folder = self.root / "runs" / stopped.run_id / "story" / "ep_001"
        check = json.loads(json.loads((folder / "agent_log.json").read_text(encoding="utf-8"))["check"])
        self.assertFalse(check["passed"], "check.py ran the package, not the module the session wrote")
        self.assertFalse((folder / "check.py").exists())
        self.assertIn('"-P"', (commands_folder(folder) / "check.py").read_text(encoding="utf-8"))

    def test_a_session_that_changes_its_commands_is_refused(self):
        tamper = (DRAFT_LINE + 'context = json.load(open(prefix + "context.json", encoding="utf-8"))\n'
                  'json.dump({**context, "critiques": 99}, open(prefix + "context.json", "w", encoding="utf-8"))\n')
        stopped = self.run_with(agent_variant(self.root.parent, [(DRAFT_LINE, tamper)], fixtures_script()))
        self.assertEqual((stopped.status, stopped.stages["story"].error.code), ("blocked", "story_agent_failed"))
        self.assertIn("verändert", stopped.stages["story"].error.message)

    def test_the_review_holds_the_first_draft_to_the_runs_own_checks(self):
        """Before, the review stage checked a draft against the run's inputs only on a resume from its checkpoint; the
        first draft rested on the session's final check alone."""
        uncited = ('draft["segments"][0]["knowledge_refs"] = []\ndraft["segments"][1]["knowledge_refs"] = []\n' +
                   DRAFT_LINE)
        with patch("podcast_automate.story_agent.draft_errors", return_value=[]):
            stopped = self.run_with(agent_variant(self.root.parent, [(DRAFT_LINE, uncited)], fixtures_script()))
        self.assertEqual((stopped.status, stopped.stages["review"].error.code), ("blocked", "story_agent_failed"))
        self.assertIn("Core findings", stopped.stages["review"].error.message)

    def test_an_episode_published_without_a_plan_publishes_and_its_old_plan_goes(self):
        """A revision's session could finish without plan.md, and publishing then stopped on every resume."""
        done = self.run_with(fake_agent(self.root.parent, fixtures_script()))
        work = self.root / "runs" / done.run_id
        self.assertTrue((self.root / "episodes" / "ep_001" / "story_plan.md").is_file())
        (work / "story" / "ep_001" / "plan.md").unlink()
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.story_model):
            resumed = run_script(self.root, resume=True, run_id=done.run_id)
        self.assertEqual(resumed.status, "completed", {k: v.error for k, v in resumed.stages.items() if v.error})
        self.assertFalse((self.root / "episodes" / "ep_001" / "story_plan.md").exists())

    def test_a_revision_carries_the_supplements_of_the_run_it_revises(self):
        first = self.run_with(fake_agent(self.root.parent, fixtures_script()))
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=self.story_model), \
             patch("podcast_automate.claude_code.claude_command", return_value=fake_agent(self.root.parent)):
            revised = run_script(self.root, revise="ep_001", feedback="Ruhiger.")
        inputs = json.loads((self.root / "runs" / revised.run_id / "inputs.json").read_text(encoding="utf-8"))
        self.assertEqual(inputs["revision"]["supplement_runs"], [first.run_id])
        from podcast_automate.script_pipeline import carried_runs
        self.assertEqual(carried_runs(self.root, inputs["revision"]), [self.root / "runs" / first.run_id])
        self.assertEqual(carried_runs(self.root, None), [])

    def test_a_citation_older_material_lacks_does_not_write_the_episode_again(self):
        """The commands' context names a provided work's citation since 2026-12-23. The material a session is signed by
        does not, so an episode accepted before still stands for the same task."""
        root = self.root.resolve()
        _, dossier, _, sources, given = load_research(root, self.config)
        dossier.assembled = True
        plan, work = example_plan(), root / "runs/run_story"

        def built(index):
            return material(SimpleNamespace(root=root, work=work, config=self.config, dossier=dossier, context=given,
                                            sources=index, style_notes="", story_for=lambda entry: []), plan, plan.episodes[0])
        before, _ = built(sources)
        citation = "Kuran: Private Truths, Public Lies (1995)"
        now, context = built(sources.model_copy(update={"sources": [
            source.model_copy(update={"citation": citation, "title": "Another title"}) for source in sources.sources]}))
        self.assertTrue(before["sections"])
        self.assertEqual({row["citation"] for row in context["sources"]}, {citation})
        folder, task = work / "story/ep_001", "The task as it read then."
        write_json(folder / "material.json", before)
        (folder / "TASK.md").write_text(task, encoding="utf-8")
        changed = {**now, "sections": [{**now["sections"][0], "text": "Another passage."}, *now["sections"][1:]]}
        for version in LEGACY_SESSION_VERSIONS:
            signed = digest({"version": version, "input": "inputs", "material": before, "task": task})
            self.assertTrue(same_task(folder, signed, "inputs", now), version)
            self.assertFalse(same_task(folder, signed, "inputs", changed), version)


def fixtures_script():
    from tests.script_fixtures import example_script
    return example_script()


class SessionUnitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name) / "story" / "ep_001"
        self.folder.mkdir(parents=True)

    def turns(self, count, words, minutes=60):
        """A draft of ``count`` turns of 400 ms over the two chapters of ``entry``, ``words`` words in all."""
        per = [words // count + (1 if i < words % count else 0) for i in range(count)]
        return EpisodeScript(episode_id="ep_001", title="Probe", purpose="deep_dive",
                             chapters=[Chapter(chapter_id="s1", title="Eins"), Chapter(chapter_id="s2", title="Zwei")],
                             segments=[segment(f"t{i:03d}", "s1" if i < count // 2 else "s2",
                                               "host_a" if i % 2 else "host_b", " ".join(["Wort"] * n),
                                               ["f_a"] if i < count // 2 else ["f_b"]) for i, n in enumerate(per)])

    def test_an_hour_long_episode_has_room_for_its_pauses_under_the_sixty_minute_cap(self):
        """Before, the target ignored the pauses the 60-minute cap counts: 60 planned minutes at 150 words a minute gave
        a floor of 8,550 words, and three hosts' 460 turns of 400 ms left room for 8,540."""
        from podcast_automate.script_checks import validate_script, word_ceiling
        from podcast_automate.story_agent import agent_length, draft_length, legacy_length
        planned = entry().model_copy(update={"target_minutes": 60})
        old = legacy_length(planned, 150)
        self.assertEqual((old["minimum_words"], old["target_words"]), (8550, 9000))
        budget = agent_length(planned, 150)
        self.assertLess(budget["target_words"], 9000, "the budget reserves the expected pauses")
        self.assertGreaterEqual(budget["minimum_words"], math.ceil(budget["target_words"] * TARGET_SHARE))
        window = draft_length(old, self.turns(460, 8000), 150)
        self.assertEqual(window["ceiling_words"], word_ceiling(150, 460 * 400 / 60_000))
        self.assertEqual(window["ceiling_words"], 8540, "below the old floor of 8,550")
        self.assertLessEqual(window["minimum_words"], window["target_words"])
        self.assertLessEqual(window["target_words"], window["ceiling_words"])
        draft = self.turns(460, window["minimum_words"])
        self.assertEqual(validate_script(draft, planned, rate=150), [])
        (self.folder / "plan.md").write_text("# Plan\n", encoding="utf-8")
        context = {"entry": planned.model_dump(), "roles": ["host_a", "host_b"], "assembled": False, "sources": [],
                   "length": old, "rate": 150, "root": str(self.folder), "sections": [], "critiques": 4}
        with patch("podcast_automate.story_agent.corpus_sections", return_value=[]):
            errors = draft_errors(self.folder, draft, context=context)
            long_pauses = self.turns(460, window["minimum_words"])
            for turn in long_pauses.segments:
                turn.pause_after_ms = 2000
            stretched = draft_errors(self.folder, long_pauses, context=context)
        self.assertEqual(errors, [])
        # Pauses beyond a turn's default count against the cap, but never lower the floor.
        self.assertEqual(draft_length(old, long_pauses, 150)["minimum_words"], window["minimum_words"])
        self.assertTrue(any("holds at most" in error for error in stretched), stretched)
        # An episode well under the cap keeps the budget it always had.
        short = entry().model_copy(update={"target_minutes": 30})
        self.assertEqual(agent_length(short, 150), legacy_length(short, 150))

    def test_a_draft_without_a_plan_is_refused(self):
        script = self.turns(4, 40, 1)
        context = {"entry": entry().model_dump(), "roles": ["host_a", "host_b"], "assembled": False, "sources": [],
                   "length": {"minimum_words": 1, "target_words": 40}, "root": str(self.folder), "sections": []}
        with patch("podcast_automate.story_agent.corpus_sections", return_value=[]):
            self.assertTrue(any("plan.md is missing" in e for e in draft_errors(self.folder, script, context=context)))
            (self.folder / "plan.md").write_text("# Plan\n", encoding="utf-8")
            self.assertFalse(any("plan.md" in e for e in draft_errors(self.folder, script, context=context)))

    def test_the_editor_reads_the_length_window_and_the_story_material_and_failed_calls_use_no_critique(self):
        """Before, the editor knew neither the floor nor the material, so it asked for cuts the floor then refilled and
        for scenes the material lacked; and every failed critique call counted against the four."""
        from podcast_automate.prompts import instructions
        from podcast_automate.story_agent import counted_critiques
        requests = self.folder / "requests"
        requests.mkdir()
        write_json(requests / "critique_1.json", {"draft": self.turns(2, 7, 1).model_dump_json()})
        write_json(requests / "critique_1.answer.json", {"error": "Kontingent erreicht", "code": "claude_quota_exhausted"})
        write_json(requests / "critique_2.json", {"draft": self.turns(2, 7, 1).model_dump_json()})
        asked = []
        scale = Scale(score=7, reason="Trägt.")

        def invoke(prompt, schema, version):
            asked.append((prompt, version))
            return StoryCritique(scores=CritiqueScores(tension=scale, interest=scale, storytelling=scale),
                                 keeps_from_10=[])
        pipeline = SimpleNamespace(config=SimpleNamespace(audience_level="Erwachsene"), invoke=invoke)
        context = {"critiques": 1, "length": {"minimum_words": 10, "target_words": 12}, "rate": 130}
        story = [{"item_id": "i1", "kind": "scene", "text": "Der Bischof kam.", "source_ref": "src_a#sec_1"}]
        self.assertEqual(serve_critiques(pipeline, self.folder, context, story), 1)
        prompt, version = asked[0]
        self.assertEqual(version, CRITIQUE_VERSION)
        payload = json.loads(prompt.splitlines()[-1])
        self.assertEqual(payload["length"], {"words": 7, "minimum_words": 10, "target_words": 12})
        self.assertEqual(payload["story_material"], [{"kind": "scene", "text": "Der Bischof kam."}])
        self.assertIn("never take the script below minimum_words", instructions("story_critique"))
        self.assertIn("scores", json.loads((requests / "critique_2.answer.json").read_text(encoding="utf-8")),
                      "the failed call used none of the one critique allowed")
        self.assertEqual(counted_critiques(requests), 1)
        write_json(requests / "critique_3.json", {"draft": self.turns(2, 7, 1).model_dump_json()})
        serve_critiques(pipeline, self.folder, context, story)
        self.assertIn("refused", json.loads((requests / "critique_3.answer.json").read_text(encoding="utf-8")))

    def critic(self, *scores):
        """A pipeline whose editor rates one draft after the other with ``scores`` on all three scales; and its calls."""
        asked, left = [], list(scores)

        def invoke(prompt, schema, version):
            asked.append((json.loads(prompt.splitlines()[-1]), version, prompt))
            scale = Scale(score=left.pop(0), reason="Trägt.")
            return StoryCritique(scores=CritiqueScores(tension=scale, interest=scale, storytelling=scale),
                                 keeps_from_10=[CritiquePoint(segment_ids=["t000"], problem=f"Zu lang {len(asked)}.",
                                                              fix="Kürzen.")])
        return SimpleNamespace(config=SimpleNamespace(audience_level="Erwachsene"), invoke=invoke), asked

    def ask(self, pipeline, draft, rated, allowed=4):
        """One critique request of a session, answered by the run."""
        requests = self.folder / "requests"
        requests.mkdir(exist_ok=True)
        request = requests / f"critique_{len(list(requests.glob('*.answer.json'))) + 1}.json"
        write_json(request, {"draft": draft.model_dump_json()})
        serve_critiques(pipeline, self.folder, {"critiques": allowed}, None, rated)
        return json.loads(request.with_suffix(".answer.json").read_text(encoding="utf-8"))

    def test_a_later_critique_knows_the_earlier_ones_and_what_changed(self):
        """2026-12-23 review: every critique read the script as if for the first time: asked for role-plays, then
        called them overused (Geld S2 ep_013), and rounds three and four contradicted each other."""
        pipeline, asked = self.critic(6, 7)
        first, second = self.turns(4, 40, 1), self.turns(4, 40, 1)
        second.segments[1].text = "Ganz neu erzählt."
        second.segments[3].segment_id = "t009"
        rated = []
        self.assertNotIn("standing", self.ask(pipeline, first, rated))
        self.assertNotIn("standing", self.ask(pipeline, second, rated), "the round improved")
        (one, version_one, prompt_one), (two, version_two, prompt_two) = asked
        self.assertEqual((version_one, version_two), (CRITIQUE_VERSION, FOLLOWUP_CRITIQUE_VERSION))
        self.assertNotIn("earlier_critiques", prompt_one, "the calibrated first critique reads as before")
        self.assertIn("Never ask to undo or cut what an earlier point asked for", prompt_two)
        self.assertEqual([(row["scores"]["tension"], row["points"][0]["problem"]) for row in two["earlier_critiques"]],
                         [(6, "Zu lang 1.")])
        self.assertEqual((two["changed_segments"], two["removed_segments"]), (["t001", "t009"], ["t003"]))
        self.assertEqual([row["round"] for row in rated_drafts(self.folder)], [1, 2], "kept beside the session's folder")

    def rounds(self, *scores, allowed=4):
        """A session that asks for one critique more than ``scores`` holds, each time for a draft of its own: the
        answers, the drafts and the calls."""
        for path in (self.folder / "requests").glob("*"):
            path.unlink()
        pipeline, asked = self.critic(*scores)
        drafts, rated = [self.turns(4, 40 + number, 1) for number in range(len(scores) + 1)], []
        return [self.ask(pipeline, draft, rated, allowed) for draft in drafts], drafts, asked

    def best(self):
        return json.loads((self.folder / "best_draft.json").read_text(encoding="utf-8"))

    def test_a_round_that_did_not_improve_names_the_best_draft_and_two_in_a_row_end_the_critiques(self):
        """2026-12-23 review: 23 of 67 sessions ended on a draft rated lower than an earlier one of theirs. Ending at
        the first such round would have cost 17 of them a later, better draft; at the second in a row, few."""
        answers, drafts, asked = self.rounds(7, 6, 5)
        self.assertNotIn("standing", answers[0])
        self.assertIn("best_draft.json holds the best-rated draft (critique 1, 7/7/7)", answers[1]["standing"])
        self.assertIn("critique.py answers again", answers[1]["standing"])
        self.assertIn("scores", answers[2], "the round after a miss is answered")
        self.assertIn("critique.py answers no more: go back to that draft", answers[2]["standing"])
        self.assertIn("answers no more", answers[3]["refused"])
        self.assertEqual((self.best(), len(asked)), (drafts[0].model_dump(), 3))
        # A better round after a miss starts the count again: all four are answered.
        answers, drafts, asked = self.rounds(7, 6, 8, 7)
        self.assertNotIn("standing", answers[2])
        self.assertIn("(critique 3, 8/8/8)", answers[3]["standing"])
        self.assertIn("answers no more", answers[3]["standing"], "the last critique allowed")
        self.assertEqual((self.best(), len(asked)), (drafts[2].model_dump(), 4))
        self.assertIn("at most 4 times", answers[4]["refused"])

    def test_of_equal_ratings_the_later_draft_stays_and_a_cut_sessions_critiques_count(self):
        answers, drafts, _ = self.rounds(7, 7, 7)
        self.assertIn("Go on from this draft", answers[1]["standing"])
        self.assertIn("finish with this draft", answers[2]["standing"])
        self.assertEqual(self.best(), drafts[2].model_dump(), "it holds the later fixes")
        # A revision has two critiques: the rule never takes one from it.
        answers, _, asked = self.rounds(7, 6, allowed=2)
        self.assertIn("critique.py answers no more: go back to that draft", answers[1]["standing"])
        self.assertEqual(len(asked), 2)
        # A repeated session's critiques count with those of the cut one.
        rated = rated_drafts(self.folder)
        for path in (self.folder / "requests").glob("*"):
            path.unlink()
        self.assertIn("at most 1 times", self.ask(self.critic(8)[0], drafts[0], rated[:1], allowed=1)["refused"])

    def test_the_best_rated_draft_that_passes_is_taken(self):
        (self.folder / "plan.md").write_text("# Plan\n", encoding="utf-8")
        context = {"entry": entry().model_dump(), "roles": ["host_a", "host_b"], "assembled": False, "sources": [],
                   "length": {"minimum_words": 100, "target_words": 130}, "root": str(self.folder), "sections": []}
        good, worse, short, unrated = (self.turns(4, words, 1) for words in (130, 131, 20, 132))

        def row(number, score, draft):
            return {"round": number, "scores": {"tension": score, "interest": score, "storytelling": score}, "points": [],
                    "draft": json.loads(draft.model_dump_json())}

        def taken(final, *rated):
            (self.folder / "draft.json").write_text(final if isinstance(final, str) else final.model_dump_json(),
                                                    encoding="utf-8")
            return accepted_draft(self.folder, list(rated), context)
        with patch("podcast_automate.story_agent.corpus_sections", return_value=[]):
            draft, note = taken(worse, row(1, 7, good), row(2, 6, worse))
            self.assertEqual((draft, note["critique"], note["instead_of"]["critique"]), (good, 1, 2))
            # A better-rated draft that fails the checks is never taken.
            self.assertEqual(taken(worse, row(1, 9, short), row(2, 6, worse)), (worse, None))
            self.assertEqual(taken(good, row(1, 6, worse), row(2, 7, good)), (good, None))
            self.assertEqual(taken(unrated, row(1, 7, good)), (unrated, None), "changed since its last critique")
            # A session that ends on a draft the checks refuse, or on none, still leaves the best one that passes.
            for final in (short, "{"):
                draft, note = taken(final, row(1, 7, good), row(2, 6, worse))
                self.assertEqual((draft, note["instead_of"]), (good, "draft.json"))
            with self.assertRaises(AppError) as caught:
                taken(short, row(1, 9, short))
        self.assertEqual(caught.exception.code, "story_agent_failed")

    def test_drafts_and_cut_sessions_of_earlier_versions_stand(self):
        """A reworded task or a new key in the material must not write an accepted episode again, nor make a cut session
        start from nothing: the folder's own files prove what the old signature stood for."""
        work = self.folder.parent.parent
        task = "The task as it read then.\nPython."
        data = {"brief": {"language": "de-DE"}, "length": {"minimum_words": 1, "target_words": 2},
                "findings": [{"id": "f_a", "statement": "Es war so."}]}
        today = {**data, "findings": [{**data["findings"][0], "not_covered_by_source": ["so"]}]}
        pipeline = SimpleNamespace(work=work, root=work, input_hash="inputs",
                                   config=SimpleNamespace(language="de-DE", third_host=None))
        draft = work / "drafts" / "ep_001.json"
        write_json(draft, {"text": "Folge"})
        prepared = []

        def write(version, now, accepted=True):
            """write_episode over what a session of ``version`` left, accepted or cut; the files a new one starts from."""
            stamp = digest({"version": version, "input": "inputs", "material": data, "task": task})
            write_json(self.folder / "material.json", data)
            (self.folder / "TASK.md").write_text(task, encoding="utf-8")
            (self.folder / "draft.json").write_text("{}", encoding="utf-8")
            write_json(commands_folder(self.folder) / "context.json", {"signature": stamp})
            write_json(draft.with_suffix(".checkpoint.json"), {"input_hash": stamp if accepted else "none",
                                                               "sha256": file_hash(draft)})
            with patch("podcast_automate.story_agent.material", return_value=(now, {"rate": 130})), \
                 patch("podcast_automate.cast.cast_note", return_value=""), \
                 patch("podcast_automate.story_agent.session_files", return_value={}), \
                 patch("podcast_automate.story_agent.prepare",
                       side_effect=lambda *a, **k: prepared.append(sorted(k["files"])) or {}), \
                 patch("podcast_automate.story_agent.run_agent", side_effect=RuntimeError("a new session")):
                try:
                    return write_episode(pipeline, SimpleNamespace(episodes=[]), entry())
                except RuntimeError:
                    return prepared[-1]
        stands = [draft, draft.with_suffix(".checkpoint.json")]
        shorter = {**today, "length": {"minimum_words": 1, "target_words": 1}}
        changed = {**today, "findings": [{"id": "f_a", "statement": "Es war anders."}]}
        self.assertEqual(write("story_agent.v6-commands", today), stands)
        # A v5 session's length ignored the pauses; what it follows from is signed with the inputs.
        self.assertEqual(write("story_agent.v5-audience", shorter), stands)
        for version, now in (("story_agent.v6-commands", shorter), ("story_agent.v6-commands", changed),
                             ("story_agent.v0-unknown", today)):
            self.assertEqual(write(version, now), [], (version, "a new session that starts from nothing"))
        critiques = commands_folder(self.folder) / "critiques.json"
        write_json(critiques, [{"round": 1}])
        self.assertEqual(write("story_agent.v6-commands", today, accepted=False), ["draft.json"], "a cut session goes on")
        self.assertTrue(critiques.exists(), "and its critiques go on counting")
        self.assertEqual(write("story_agent.v6-commands", changed, accepted=False), [])
        self.assertFalse(critiques.exists())

    def test_a_timed_out_session_is_stopped_with_its_whole_tree(self):
        hanging = self.folder.parent / "hanging_claude.py"
        hanging.write_text("import json, sys, time\n"
                           "if sys.argv[1:3] == ['auth', 'status']:\n"
                           "    print(json.dumps({'loggedIn': True, 'authMethod': 'claude.ai'}))\n"
                           "    sys.exit(0)\n"
                           "if '-p' in sys.argv:\n"
                           "    time.sleep(60)\n", encoding="utf-8")
        limits = {"model_calls": 10, "search_rounds": 1, "sources": 1}
        pipeline = SimpleNamespace(work=self.folder.parent, text_generation={"provider": "claude_code"},
                                   limits=lambda: ResearchLimits(**limits))
        from podcast_automate import process
        with patch("podcast_automate.claude_code.claude_command", return_value=[sys.executable, str(hanging)]), \
             patch("podcast_automate.process.stop_quietly", wraps=process.stop_quietly) as stopped:
            with self.assertRaises(AppError) as caught:
                run_agent(pipeline, self.folder, timeout=-1)
        self.assertEqual(caught.exception.code, "story_agent_timeout")
        stopped.assert_called()

    def test_only_a_first_party_claude_login_runs_the_session(self):
        from podcast_automate.story_agent import session_access
        pipeline = SimpleNamespace(text_generation={"provider": "claude_code"})
        for provider, allowed in ((None, True), ("firstParty", True), ("bedrock", False), ("vertex", False)):
            status = {"logged_in": True, "auth_method": "claude.ai", "subscription": "max", "api_provider": provider}
            with patch("podcast_automate.claude_code.login_status", return_value=status):
                if allowed:
                    self.assertFalse(session_access(pipeline, ["claude"])[0])
                else:
                    with self.assertRaises(AppError) as caught:
                        session_access(pipeline, ["claude"])
                    self.assertEqual(caught.exception.code, "authentication_required")

    def test_the_task_and_the_allowed_tools_name_the_commands_beside_the_folder(self):
        from podcast_automate.story_agent import COMMANDS, command_prefix
        prefix = command_prefix(self.folder)
        self.assertEqual(prefix, "../ep_001.commands/")
        text = task_text("de-DE", 20, revision=True, commands=prefix, python="python3")
        for command in ("check.py", "critique.py", "search.py", "read.py"):
            self.assertIn(f"`python3 ../ep_001.commands/{command}", text)
        self.assertNotIn("`python ", text)
        with patch("podcast_automate.story_agent.interpreter", return_value="python3"):
            args = session_command(["claude"], folder=self.folder)
        self.assertEqual(args[args.index("--allowedTools") + 1].split(","),
                         ["Read(./**)", "Edit(./**)",
                          *(f"Bash(python3 ../ep_001.commands/{name}.py:*)" for name in COMMANDS)])

    def test_the_file_tools_reach_the_session_folder_only(self):
        """2026-12-23 review: the allowed tools were the bare names, which allow a file tool every path: the session
        could read the whole disk, write anywhere the user can and change its own command scripts. Claude Code matches
        no rule Write(path), Glob(path) or Grep(path): Edit(path) and Read(path) decide for all of them."""
        from podcast_automate.story_agent import allowed_tools, rule_path
        args = session_command(["claude"], folder=self.folder, restricted=True)
        self.assertEqual(allowed_tools("../x/").split(",")[:2], ["Read(./**)", "Edit(./**)"])
        rules = args[args.index("--allowedTools") + 1].split(",")
        for tool in ("Read", "Write", "Edit", "Glob", "Grep", "Bash"):
            self.assertNotIn(tool, rules)
        self.assertEqual([rule for rule in rules if rule.startswith("Bash") and not rule.startswith("Bash(python ../ep_001")], [])
        self.assertIn("--restricted", args)
        self.assertNotIn("--restricted", session_command(["claude"], folder=self.folder))
        # The second lock names the commands folder itself.
        denied = json.loads(args[args.index("--settings") + 1])["permissions"]["deny"]
        self.assertIn(f"Edit({rule_path(commands_folder(self.folder).resolve())}/**)", denied)
        # A drive reads as //c/, and what a rule or its pattern reads as its own is escaped.
        self.assertEqual(rule_path(PurePosixPath("/home/a b/p (1)/x[2]")), "//home/a b/p \\(1\\)/x\\\\[2\\\\]")
        self.assertEqual(rule_path(PureWindowsPath(r"C:\Users\me\p")), "//c/Users/me/p")

    def test_only_a_claude_code_known_to_have_the_restricted_mode_gets_it(self):
        from podcast_automate.story_agent import installed_cli, restricted_mode
        cli = self.folder / "cli.py"
        for answer, expected in (("2.1.293 (Claude Code)", True), ("2.1.292 (Claude Code)", False), ("", False)):
            cli.write_text(f"print({answer!r})", encoding="utf-8")
            self.assertEqual(restricted_mode(installed_cli([sys.executable, str(cli)])), expected, answer)
        self.assertFalse(restricted_mode(installed_cli([str(self.folder / "missing")])))

    def test_the_session_finds_python_and_starts_without_the_users_memory(self):
        """2026-12-23 review: the task says ``python``, which macOS and most Linux systems do not have; and 101 sessions
        loaded, some also wrote, the user's own Claude Code notes on the project."""
        from podcast_automate.story_agent import interpreter, session_environment
        recording = self.folder.parent / "recording.py"
        recording.write_text(
            "import json, os, sys\n"
            "if sys.argv[1:3] == ['auth', 'status']:\n"
            "    print(json.dumps({'loggedIn': True, 'authMethod': 'claude.ai'}))\n"
            "    sys.exit(0)\n"
            "if '-p' in sys.argv:\n"
            "    json.dump(dict(os.environ), open('environment.json', 'w', encoding='utf-8'))\n"
            "print(json.dumps({'result': 'Finished.', 'is_error': False}))\n", encoding="utf-8")
        limits = {"model_calls": 10, "search_rounds": 1, "sources": 1}
        pipeline = SimpleNamespace(work=self.folder.parent, text_generation={"provider": "claude_code"},
                                   limits=lambda: ResearchLimits(**limits))
        with patch("podcast_automate.claude_code.claude_command", return_value=[sys.executable, str(recording)]):
            run_agent(pipeline, self.folder, context={"critiques": 1})
        seen = json.loads((self.folder / "environment.json").read_text(encoding="utf-8"))
        own = Path(sys.executable).parent
        self.assertEqual(seen.get("PATH", seen.get("Path")).split(os.pathsep)[0], str(own))
        self.assertTrue(any((own / (interpreter() + end)).is_file() for end in ("", ".exe")), "the name it is told exists there")
        self.assertEqual(seen.get("CLAUDE_CODE_DISABLE_AUTO_MEMORY"), "1")
        self.assertEqual(session_environment({"Path": "x"}), {"Path": os.pathsep.join([str(own), "x"])})
        with patch("podcast_automate.story_agent.sys.executable", str(self.folder / "python3.13")):
            self.assertEqual(interpreter(), "python3.13")

    def test_grep_works_in_the_folder_although_the_project_ignores_everything(self):
        """2026-12-23 review: the task sends the agent to Grep in earlier/, which found nothing: a project folder's
        .gitignore hides everything, and Claude Code's Grep honours it. An .ignore file outranks it."""
        prepare(self.folder, material={}, context={}, task="TASK")
        self.assertEqual((self.folder / ".ignore").read_text(encoding="utf-8").splitlines(), ["!*", "attempts/"])


if __name__ == "__main__":
    unittest.main()
