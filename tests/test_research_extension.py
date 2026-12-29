"""A run that extends a finished research by added focus questions: what it keeps, what it asks, what it refuses (D-292)."""
import contextlib
import io
import json
import shutil
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from podcast_automate.cli import main
from podcast_automate.errors import AppError
from podcast_automate.question_research import validate_plan
from podcast_automate.question_scope import QuestionScopeReview, scoped_plan
from podcast_automate.question_sources import inherited_attempts, restore_attempts
from podcast_automate.research import run_research
from podcast_automate.research_extension import added_requirements, merged_discovery, offer
from podcast_automate.research_ledger import load_index, read_value, save_value
from podcast_automate.research_models import (MAX_SEARCH_QUESTIONS, ResearchDiscovery, ResearchQuestion, SourceCandidate,
                                              SourceIndex)
from podcast_automate.research_quality import FollowUpAssessment, ResearchAssessment
from podcast_automate.research_tasks import AnswerReview, QuestionPlan, ResearchDecision
from podcast_automate.run_budget import approve_research_plan
from podcast_automate.scripting import load_research
from podcast_automate.sources import load_library
from podcast_automate.storage import digest, file_hash, load_project, read_yaml, write_json, write_yaml
from podcast_automate.studio import Studio
from podcast_automate.studio_worker import perform
from tests import research_fixtures as fixtures
from tests.question_fixtures import task_value

MODEL = "podcast_automate.research.CodexAdapter.structured"
ADDED = "How is an energy model trained?"


def snapshot(folder):
    return {path.relative_to(folder).as_posix(): file_hash(path) for path in sorted(folder.rglob("*")) if path.is_file()}


class ExtensionCase(fixtures.ResearchProjectCase):
    """A brief with one focus question, researched as a definition and a synthesis that answers the central question."""

    def setUp(self):
        super().setUp()
        self.payloads = []
        self.edit(focus_questions=["What is energy?"])
        # Every address has a text of its own, so a new source is no duplicate of a stored one.
        self.download.side_effect = lambda url: (fixtures.HTML.replace(b"These sentences", f"{url} says so. These sentences".encode()),
                                                 "text/html", url)

    def edit(self, **changes):
        self.config = self.config.model_copy(update=changes)
        write_yaml(self.root / "project.yaml", self.config.model_dump(mode="json"))

    def ask(self, prompt, schema, directory, **kwargs):
        payload = json.loads(prompt.splitlines()[-1])
        self.payloads.append((schema, payload, kwargs.get("prompt_version", "")))
        if schema is ResearchDiscovery and "answered_focus_questions" in payload:
            self.calls.append(schema)
            return ResearchDiscovery(topic="Test topic", questions=[
                ResearchQuestion(id="q_energy", question="How is it trained?", search_query="energy model training")],
                candidates=[SourceCandidate(url=url, title=url, authors=[], published_date="", rationale="New.",
                                            primary_source=True) for url in ("https://example.org/paper0", "https://example.org/new")],
                limitations=["A second limited search."]), {"research_performed": True, "web_search_events": 1}
        if schema is QuestionPlan and "answered_questions" in payload:
            self.calls.append(schema)
            count = min(2, payload["planning_budget"]["max_tasks"])
            return QuestionPlan(tasks=[{**task_value(f"task_training_{n}"), "requirement_ids": ["rq_003"],
                                        "question_ids": ["q_energy_2"]} for n in range(1, count + 1)]), {}
        if schema is QuestionPlan:
            self.calls.append(schema)
            return QuestionPlan(tasks=[{**task_value(), "requirement_ids": ["rq_002"]},
                                       {**task_value("task_whole", "synthesis"), "requirement_ids": ["rq_001"],
                                        "depends_on": ["task_definition"]}]), {}
        result, metadata = self.model(prompt, schema, directory, **kwargs)
        if schema is ResearchDecision and "New verified prerequisites were added" in json.dumps(payload):
            result.answer.summary += " Training sets them."
        return result, metadata

    def research(self, **options):
        with patch(MODEL, side_effect=self.ask):
            return run_research(self.root, **options)

    def finished(self):
        run = self.research()
        self.assertEqual(run.status, "completed", run.model_dump())
        self.calls.clear()
        self.payloads.clear()
        return run

    def work(self, run):
        return self.root / "runs" / run.run_id

    def state(self, run):
        return read_value(self.work(run) / "question_research/state.json")

    def asked(self, schema):
        return [payload for asked, payload, _ in self.payloads if asked is schema]


class ExtensionRunTests(ExtensionCase):
    def test_an_extension_researches_only_the_added_question_and_keeps_every_verified_answer(self):
        first = self.finished()
        before, earlier = self.state(first), snapshot(self.work(first))
        stored = {path.name for path in (self.root / "sources/processed" / first.run_id).glob("*.json")}
        downloads = self.download.call_count
        self.edit(focus_questions=["What is energy?", ADDED])
        second = self.research(extend=first.run_id)
        self.assertEqual(second.status, "completed", second.model_dump())
        state = self.state(second)
        # The search and the plan are asked for the added question alone, and are told what is answered already.
        search = self.asked(ResearchDiscovery)[0]
        self.assertEqual([row["id"] for row in search["requirements"]], ["rq_003"])
        self.assertEqual((search["focus_questions"], search["answered_focus_questions"]), ([ADDED], ["What is energy?"]))
        self.assertEqual([row["url"] for row in search["library"]], ["https://example.org/paper0"])
        plan = self.asked(QuestionPlan)[0]
        self.assertEqual([row["id"] for row in plan["brief"]["requirements"]], ["rq_003"])
        self.assertEqual([row["id"] for row in plan["answered_questions"]], ["task_definition", "task_whole"])
        self.assertEqual([row["id"] for row in plan["questions"]], ["q_energy_2"])
        self.assertEqual(plan["planning_budget"]["max_tasks"], 4)
        # The definition's answer is the finished run's, word for word, and no call was made for it.
        self.assertEqual(state["tasks"]["task_definition"], before["tasks"]["task_definition"])
        self.assertEqual({row["task"] for row in state["call_timings"]},
                         {None, "task_training_1", "task_training_2", "task_whole"})
        # The synthesis of the central question was sent back once the added answers were verified, and names them.
        whole = state["tasks"]["task_whole"]
        self.assertEqual((whole["status"], whole["revalidations"], len(whole["reopenings"])), ("verified", 1, 0))
        self.assertEqual(set(whole["verification"]["prerequisite_hashes"]),
                         {"task_definition", "task_training_1", "task_training_2"})
        asked = [p for p in self.asked(ResearchDecision) if p["task"]["id"] == "task_whole"]
        self.assertIn("New verified prerequisites were added", json.dumps(asked[0]))
        self.assertEqual(self.payloads.index(next(row for row in self.payloads if row[1] is asked[0])) >
                         max(i for i, row in enumerate(self.payloads) if row[0] is AnswerReview
                             and row[1]["task"]["id"].startswith("task_training")), True)
        # The overall assessment is a follow-up: the definition's requirement keeps its verdict.
        self.assertEqual(self.asked(ResearchAssessment), [])
        self.assertEqual([p["follow_up"]["requirements_in_scope"] for p in self.asked(FollowUpAssessment)], [["rq_001", "rq_003"]])
        # The dossier holds both runs' answers; the sources are the new run's own, only the new one was fetched.
        dossier = read_yaml(self.root / "research/dossier.yaml")
        self.assertEqual([row["task_id"] for row in dossier["answers"]],
                         ["task_definition", "task_whole", "task_training_1", "task_training_2"])
        self.assertEqual({row["question_id"] for row in dossier["coverage"]}, {"q_energy", "q_energy_2"})
        self.assertEqual(self.download.call_count, downloads + 1)
        index = json.loads((self.work(second) / "source_index.json").read_text(encoding="utf-8"))
        self.assertEqual([s["raw_path"].split("/")[2] for s in index["sources"]], [second.run_id] * 2)
        self.assertLess(stored, {path.name for path in (self.root / "sources/processed" / second.run_id).glob("*.json")})
        self.assertEqual({d.id for d in load_library(self.root, second.run_id).values()}, {s["id"] for s in index["sources"]})
        # What the run measured counts over its own two sub-questions; the finished run stays as it was.
        calibration = json.loads((self.root / "research/calibration.json").read_text(encoding="utf-8"))
        self.assertEqual((calibration["tasks"], calibration["run_id"]), (2, second.run_id))
        self.assertEqual(snapshot(self.work(first)), earlier)
        self.assertEqual(json.loads((self.root / "research/latest.json").read_text(encoding="utf-8"))["run_id"], second.run_id)
        # A resume of the finished extension asks nothing, and nothing is left to extend.
        self.calls.clear()
        self.assertEqual(self.research(resume=True, run_id=second.run_id).status, "completed")
        self.assertEqual(self.calls, [])
        self.assertIsNone(offer(self.root, load_project(self.root)))

    def test_the_plan_gate_shows_and_cuts_only_the_added_questions(self):
        first = self.finished()
        before = self.state(first)
        self.edit(focus_questions=["What is energy?", ADDED])
        waiting = self.research(extend=first.run_id, plan_review="required")
        error = waiting.stages["dossier"].error
        self.assertEqual((waiting.status, error.code), ("blocked", "research_plan_review"))
        projection = json.loads((self.work(waiting) / "question_research/plan_projection.json").read_text(encoding="utf-8"))
        self.assertEqual((projection["tasks"], projection["tasks_pending"], projection["earlier_tasks"], projection["content_cap"]),
                         (2, 2, 2, 4))
        # The address the finished run read is not this run's use of its source limit; the new one is.
        self.assertEqual(projection["sources_used"], 1)
        self.assertIn("Die 2 Teilfragen der früheren Recherche sind beantwortet", error.message)
        self.assertNotIn(ResearchDecision, self.calls)
        # A cap plans the added questions again; the answered ones and their answers stay.
        approve_research_plan(self.root, waiting.run_id, max_tasks=1)
        self.calls.clear()
        again = self.research(resume=True, run_id=waiting.run_id, plan_review="required")
        self.assertEqual(again.stages["dossier"].error.code, "research_plan_review")
        state = self.state(waiting)
        self.assertEqual([spec["id"] for spec in state["plan"]["tasks"]], ["task_definition", "task_whole", "task_training_1"])
        self.assertEqual(state["plan"]["tasks"][1]["depends_on"], ["task_definition", "task_training_1"])
        self.assertEqual({tid: row["status"] for tid, row in state["tasks"].items()},
                         {"task_definition": "verified", "task_whole": "verified", "task_training_1": "pending"})
        self.assertEqual(state["tasks"]["task_whole"], before["tasks"]["task_whole"])
        approve_research_plan(self.root, waiting.run_id)
        done = self.research(resume=True, run_id=waiting.run_id, plan_review="required")
        self.assertEqual(done.status, "completed", done.model_dump())

    def test_a_run_stopped_between_its_stages_goes_on_with_what_it_saved(self):
        first = self.finished()
        self.edit(focus_questions=["What is energy?", ADDED])
        ask = self.ask

        def interrupted(prompt, schema, directory, **kwargs):
            if schema is QuestionScopeReview:
                raise AppError("Kontingent erschöpft", code="quota_exhausted", status="waiting_for_quota")
            return ask(prompt, schema, directory, **kwargs)
        with patch(MODEL, side_effect=interrupted):
            paused = run_research(self.root, extend=first.run_id)
        self.assertEqual(paused.status, "waiting_for_quota")
        downloads = self.download.call_count
        self.calls.clear()
        done = self.research(resume=True, run_id=paused.run_id)
        self.assertEqual(done.status, "completed", done.model_dump())
        # Neither the search, its downloads nor the plan is made again.
        self.assertEqual((self.calls.count(ResearchDiscovery), self.calls.count(QuestionPlan)), (0, 0))
        self.assertEqual(self.download.call_count, downloads)

    def test_an_objection_the_finished_run_ended_with_is_open_again(self):
        first = self.finished()
        path = self.work(first) / "question_research/state.json"
        state = read_value(path)
        state["objections"] = {"obj_left": {"id": "obj_left", "task_id": "task_definition", "rule": "support", "status": "residual",
                                            "reason": "No page number.", "closure_condition": "A page."}}
        save_value(path, state)
        self.edit(focus_questions=["What is energy?", ADDED])
        waiting = self.research(extend=first.run_id, plan_review="required")
        self.assertEqual(self.state(waiting)["objections"]["obj_left"]["status"], "open")
        done = self.research(resume=True, run_id=waiting.run_id, plan_review="auto")
        self.assertEqual(done.status, "completed", done.model_dump())
        self.assertEqual(self.state(done)["objections"]["obj_left"]["status"], "closed")

    def test_only_a_finished_run_of_the_same_brief_with_added_questions_is_extended(self):
        first = self.finished()

        def refused(**options):
            with self.assertRaises(AppError) as raised:
                self.research(**options)
            return raised.exception.code
        self.assertEqual(refused(extend=first.run_id), "extension_brief_changed")
        for changes in ({"focus_questions": [ADDED, "What is energy?"]}, {"focus_questions": [ADDED]},
                        {"focus_questions": ["What is energy?", ADDED], "central_question": "Something else?"},
                        {"focus_questions": ["What is energy?", ADDED], "excluded_topics": ["Training"], "central_question": ""}):
            self.edit(**changes)
            self.assertEqual(refused(extend=first.run_id), "extension_brief_changed", changes)
        self.edit(focus_questions=["What is energy?", ADDED], excluded_topics=[])
        # Another voice or limit is no other brief.
        self.edit(voice_profile={"host_a": "Serena", "host_b": "Eric"})
        self.assertEqual(len(offer(self.root, self.config)["questions"]), 1)
        self.assertEqual(refused(extend=first.run_id, seed_corpus=first.run_id), "invalid_run")
        self.assertEqual(refused(resume=True, run_id=first.run_id, extend=first.run_id), "invalid_run")
        # A run that is not finished, or one from before the assembled dossier, has nothing to take over.
        manifest = read_yaml(self.work(first) / "run_manifest.yaml")
        write_yaml(self.work(first) / "run_manifest.yaml", {**manifest, "status": "blocked"})
        self.assertEqual(refused(extend=first.run_id), "extension_run_unsuitable")
        self.assertIsNone(offer(self.root, self.config))
        write_yaml(self.work(first) / "run_manifest.yaml", manifest)
        path = self.work(first) / "question_research/state.json"
        save_value(path, {**read_value(path), "prompt_generation": 2})
        write_json(self.work(first) / "question_research/plan_generation.json", {"prompt_generation": 2})
        self.assertEqual(refused(extend=first.run_id), "extension_run_unsuitable")
        self.assertIsNone(offer(self.root, self.config))
        self.assertEqual(len(list((self.root / "runs").glob("run_*"))), 1, "a refused extension starts no run")

    def test_a_local_source_changed_in_place_is_refused_before_the_added_questions_are_researched(self):
        """Codex' review of PR #40: the brief names a local source by its path, so a file edited since passed as the
        same brief. The run kept the text read before, and every script after it stopped with inputs_changed."""
        notes = self.root / "notes.txt"
        notes.write_text(fixtures.TEXT, encoding="utf-8")
        self.edit(local_sources=["notes.txt"])
        first = self.finished()
        self.edit(focus_questions=["What is energy?", ADDED])
        for text in (fixtures.TEXT + " An additional fact.", None):
            notes.unlink() if text is None else notes.write_text(text, encoding="utf-8")
            with self.assertRaises(AppError) as refused:
                self.research(extend=first.run_id)
            self.assertEqual((refused.exception.code, refused.exception.status), ("extension_brief_changed", "blocked"))
            self.assertIn("notes.txt", str(refused.exception))
        self.assertEqual((self.payloads, len(list((self.root / "runs").glob("run_*")))), ([], 1))
        # The file as it was read is the same source, and a script run accepts what the extension published.
        notes.write_text(fixtures.TEXT, encoding="utf-8")
        second = self.research(extend=first.run_id)
        self.assertEqual(second.status, "completed", second.model_dump())
        self.assertEqual(load_research(self.root, self.config)[0], second.run_id)

    def test_the_finished_run_must_not_change_while_it_is_extended(self):
        first = self.finished()
        self.edit(focus_questions=["What is energy?", ADDED])
        path = self.work(first) / "question_research/state.json"

        def changed(prompt, schema, directory, **kwargs):
            result = self.ask(prompt, schema, directory, **kwargs)
            save_value(path, {**read_value(path), "audit_round": 9})
            return result
        with patch(MODEL, side_effect=changed):
            run = run_research(self.root, extend=first.run_id)
        self.assertEqual((run.status, run.stages["discovery"].error.code), ("blocked", "inputs_changed"))


class ExtensionRuleTests(unittest.TestCase):
    def test_two_searches_questions_join_under_ids_of_their_own_beyond_one_searchs_limit(self):
        earlier = fixtures.discovery()
        many = [ResearchQuestion(id=f"q_{n}", question="?", search_query="?") for n in range(MAX_SEARCH_QUESTIONS - 1)]
        earlier = earlier.model_copy(update={"questions": [*earlier.questions, *many]})
        found = ResearchDiscovery(topic="Another", questions=[dict(id=i, question=i, search_query=i)
                                                              for i in ("q_energy", "q_energy_2", "q_new")],
                                  candidates=[*earlier.candidates, SourceCandidate(url="https://example.org/b", title="B", authors=[],
                                              published_date="", rationale="New.", primary_source=True)], limitations=["Second."])
        merged = merged_discovery(earlier, found)
        self.assertEqual([q.id for q in merged.questions[MAX_SEARCH_QUESTIONS:]], ["q_energy_2", "q_energy_2_2", "q_new"])
        self.assertEqual((merged.topic, len(merged.candidates), merged.limitations),
                         ("Test topic", 2, ["A limited fixture search.", "Second."]))
        self.assertEqual(ResearchDiscovery.model_validate(merged.model_dump()), merged)
        # The schema a search is asked with still names its own limit.
        self.assertEqual(ResearchDiscovery.model_json_schema()["properties"]["questions"]["maxItems"], MAX_SEARCH_QUESTIONS)

    def test_a_plan_that_adds_covers_the_added_requirements_with_new_ids(self):
        config = Mock(central_question="Whole?", topic="T", focus_questions=["A?", "B?"], series_goal={"understand": 3, "apply": 3})
        task = {**task_value("task_b"), "requirement_ids": ["rq_003"]}
        validate_plan(QuestionPlan(tasks=[task]), config, fixtures.discovery(), None, {}, added=["rq_003"], taken=["task_a"])
        for wrong, taken in (({**task, "requirement_ids": ["rq_002"]}, []), (task, ["task_b"])):
            with self.assertRaises(AppError) as raised:
                validate_plan(QuestionPlan(tasks=[wrong]), config, fixtures.discovery(), None, {}, added=["rq_003"], taken=taken)
            self.assertEqual(raised.exception.code, "invalid_question_plan")

    def test_a_split_never_takes_the_id_of_an_answered_question(self):
        plan = QuestionPlan(tasks=[{**task_value("task_b"), "acceptance": ["One.", "Two."]}])
        part = dict(question="?", acceptance=["x"], queries=["x"], key_terms=[])
        review = QuestionScopeReview(decisions=[dict(task_id="task_b", reason="Two.", parts=[
            {**part, "criterion_indices": [0]}, {**part, "criterion_indices": [1]}])])
        split, _ = scoped_plan(plan, review, taken=["task_b_a"])
        self.assertEqual(len({t.id for t in split.tasks} & {"task_b_a"}), 0)
        self.assertEqual([t.id for t in scoped_plan(plan, review)[0].tasks], ["task_b_a", "task_b_b"])


class ExtensionLimitTests(ExtensionCase):
    def test_what_the_finished_run_tried_is_never_fetched_again_and_not_counted(self):
        first = self.finished()
        attempts = self.work(first) / "question_research/source_attempts.json"
        save_value(attempts, sorted({*read_value(attempts), "https://example.org/refused"}))
        # A source a search of the finished run named and never loaded stays unread as well: only the new search counts.
        path = self.work(first) / "question_research/state.json"
        state = read_value(path)
        left = {**state["discovery"]["candidates"][0], "url": "https://example.org/named", "title": "Named only"}
        save_value(path, {**state, "discovery": {**state["discovery"], "candidates": [*state["discovery"]["candidates"], left]}})
        self.edit(focus_questions=["What is energy?", ADDED],
                  research_limits=self.config.research_limits.model_copy(update={"sources": 1}))
        second = self.research(extend=first.run_id)
        self.assertEqual(second.status, "completed", second.model_dump())
        folder = self.work(second) / "question_research"
        self.assertEqual(inherited_attempts(folder), {"https://example.org/paper0", "https://example.org/refused"})
        index = json.loads((self.work(second) / "source_index.json").read_text(encoding="utf-8"))
        self.assertEqual(index["failures"], [])
        self.assertEqual([s["url"] for s in index["sources"]], ["https://example.org/paper0", "https://example.org/new"])
        self.assertEqual(self.state(second)["source_attempt_count"], 1)
        self.assertEqual(restore_attempts(folder, SourceIndex.model_validate(index)),
                         {"https://example.org/paper0", "https://example.org/refused", "https://example.org/new"})

    def test_a_source_the_finished_run_left_out_for_its_limit_may_be_read_now(self):
        first = self.finished()
        folder = self.work(first) / "question_research"
        state = read_value(folder / "state.json")
        saved = read_value(folder / "indexes" / f"{state['index_hash']}.json")
        index = load_index(self.root, folder / "indexes" / f"{state['index_hash']}.json")
        failures = [{"source": "https://example.org/new", "reason": "Quellenlimit erreicht; nicht abgerufen.", "code": "source_limit"},
                    {"source": "https://example.org/gone", "reason": "404", "code": "source_http"}]
        index = index.model_copy(update={"failures": failures})
        state["index_hash"] = digest(index.model_dump())
        save_value(folder / "indexes" / f"{state['index_hash']}.json", {**saved, "failures": failures})
        save_value(folder / "state.json", state)
        self.edit(focus_questions=["What is energy?", ADDED])
        second = self.research(extend=first.run_id, plan_review="required")
        found = json.loads((self.work(second) / "source_index.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(s["url"] for s in found["sources"]), ["https://example.org/new", "https://example.org/paper0"])
        self.assertEqual([f["source"] for f in found["failures"]], ["https://example.org/gone"])


class ExtensionSurfaceTests(ExtensionCase):
    def test_added_requirements_need_the_recorded_brief(self):
        first = self.finished()
        saved = read_yaml(self.work(first) / "project_snapshot.yaml")
        longer = self.config.model_copy(update={"focus_questions": ["What is energy?", ADDED, "What is energy?"]})
        self.assertEqual(added_requirements(longer, saved, first.project_hash), [{"id": "rq_003", "question": ADDED}])
        self.assertEqual(added_requirements(longer, saved, "0" * 64), [])
        self.assertEqual(added_requirements(longer, None, first.project_hash), [])

    def test_the_studio_offers_the_extension_and_its_worker_starts_it(self):
        first = self.finished()
        # The Studio names a project by its folder, without spaces.
        workspace = Path(self.temp.name).resolve()
        self.root = Path(shutil.copytree(self.root, workspace / "projects/example"))
        app = Studio(workspace)
        self.assertIsNone(app.detail("example")["extension"])
        with self.assertRaises(AppError) as refused:
            app.start("example", {"action": "research", "extend": True})
        self.assertEqual(refused.exception.code, "extension_brief_changed")
        self.edit(focus_questions=["What is energy?", ADDED])
        self.assertEqual(app.detail("example")["extension"], {"run_id": first.run_id, "questions": [ADDED], "answered": 2})
        with patch("podcast_automate.studio.subprocess.Popen") as process:
            process.return_value.stdin = io.StringIO()
            process.return_value.stdin.close = Mock()
            process.return_value.poll.return_value = None
            app.start("example", {"action": "research", "extend": True, "seed_corpus": True})
            sent = json.loads(process.return_value.stdin.getvalue())
        app.workers.clear()
        self.assertEqual((sent["action"], sent["extend"], sent.get("seed_corpus")), ("research", first.run_id, None))
        with patch("podcast_automate.studio_worker.run_research", return_value=first) as run:
            perform(self.root, sent)
        self.assertEqual((run.call_args.kwargs["extend"], run.call_args.kwargs["plan_review"]), (first.run_id, "required"))

    def test_the_command_line_extends_a_run(self):
        first = self.finished()
        self.edit(focus_questions=["What is energy?", ADDED])
        output = io.StringIO()
        with patch(MODEL, side_effect=self.ask), contextlib.redirect_stdout(output):
            code = main(["research", str(self.root), "--backend", "codex_cli", "--extend", first.run_id, "--json"])
        self.assertEqual(code, 1)
        run = json.loads(output.getvalue())["run"]
        self.assertEqual(run["stages"]["dossier"]["error"]["code"], "research_plan_review")
        request = json.loads((self.root / "runs" / run["run_id"] / "research_request.json").read_text(encoding="utf-8"))
        self.assertEqual((request["extends"]["run_id"], request["extends"]["requirement_ids"]), (first.run_id, ["rq_003"]))
