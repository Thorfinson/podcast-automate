"""D-293: the remaining episodes of an outline written with overlap, in the order the series is told."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from podcast_automate import studio_worker
from podcast_automate.errors import AppError
from podcast_automate.models import Chapter, EpisodeScript, RunManifest, Segment, StageRecord
from podcast_automate.runner import execute_stages, manifest_path, run_observer
from podcast_automate.script_models import EpisodePlan, ScenePlan, ScriptReview, SeriesPlan
from podcast_automate.script_pipeline import EARLIER_SUFFIX, STORY_REPAIR_VERSION
from podcast_automate.scripting import STORY_STAGES, approve_outline, outline_episodes, outline_hash, run_script
from podcast_automate.series_chain import STATE, SeriesChain, keeps, leave_runs, recorded_runs, series_state
from podcast_automate.series_review import SeriesReview
from podcast_automate.storage import project_lock, read_yaml, write_json, write_yaml
from podcast_automate.story_agent import (StoryCritique, changed_turns, commands_folder, drafts_read, drafts_replaced,
                                          earlier_changes)
from tests import script_fixtures as fixtures

# Long enough for a loaded computer; a test that waits this long has failed.
WAIT = 60
OUTLINE = "run_outline"


def talk(episode, *texts):
    """A script of one chapter whose turns alternate between the hosts."""
    return EpisodeScript(episode_id=episode, title=f"Titel {episode}", purpose="deep_dive",
                         chapters=[Chapter(chapter_id="s1", title="Eins")],
                         segments=[Segment(segment_id=f"seg_{n}", scene_id="s1", chapter_id="s1",
                                           speaker_id="host_b" if n % 2 else "host_a", text=text, knowledge_refs=[])
                                   for n, text in enumerate(texts)])


def plan_of(*episodes):
    return SeriesPlan(topic="Probe", central_question="Was?", explanation_path="Erst.", scope_note="Klein.",
                      dependencies=[], omitted_findings=[], episodes=[EpisodePlan(
                          episode_id=episode, title=episode, central_question="Was?", target_minutes=1,
                          prerequisite_episodes=[], finding_ids=["f_a"], deferred_questions=[],
                          series_role="Trägt bei.", scenes=[ScenePlan(
                              scene_id="s1", title="Eins", question="Was?", purpose="worked_example",
                              finding_ids=["f_a"], explanation_steps=["Erst."])]) for episode in episodes])


class ChainCase(unittest.TestCase):
    """A chain whose runs are real manifests with stages that only take note of their turn. ``on`` names what a stage
    does: ``on[("ep_001", "review")] = callable``."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        polling = patch("podcast_automate.series_chain.POLL_SECONDS", 0.01)
        polling.start()
        self.addCleanup(polling.stop)
        self.events, self.on, self.shown, self.finished = [], {}, [], []
        self.begun = {}
        self.wish = False
        self.plan("ep_001", "ep_002", "ep_003", "ep_004")

    def plan(self, *episodes):
        self.episodes = list(episodes)
        write_json(self.root / "runs" / OUTLINE / "series_plan.json", plan_of(*episodes).model_dump())

    def seen(self, episode, stage):
        """An event set when ``stage`` of ``episode`` begins."""
        return self.begun.setdefault((episode, stage), threading.Event())

    def waits_for(self, episode, stage):
        def wait():
            self.assertTrue(self.seen(episode, stage).wait(WAIT), f"{stage} of {episode} never began")
        return wait

    def write(self, episode, run_id, place):
        path = manifest_path(self.root, run_id or f"run_{episode}")
        work = path.parent
        if run_id:
            manifest = RunManifest.model_validate(read_yaml(path))
        else:
            manifest = RunManifest(run_id=work.name, kind="script", project_hash="p", input_hash="i",
                                   stages={name: StageRecord() for name in STORY_STAGES})
            write_json(work / "script_request.json", {"episode": episode, "text_generation": {"provider": "x"}})
            (work / "series_plan.json").write_bytes((self.root / "runs" / OUTLINE / "series_plan.json").read_bytes())

        def stage(name):
            def act():
                self.events.append((episode, name, "begins"))
                self.seen(episode, name).set()
                self.on.get((episode, name), lambda: None)()
                write_json(work / f"{name}.json", {"done": True})
                if name == "publish":
                    write_yaml(self.root / "episodes" / episode / "script.yaml", talk(episode, "Hallo.").model_dump())
                    write_json(self.root / "episodes" / episode / "latest.json", {"run_id": work.name})
                self.events.append((episode, name, "ends"))
                return [work / f"{name}.json"]
            return act
        return execute_stages(self.root, manifest, path, {name: stage(name) for name in STORY_STAGES},
                              may_start=place.may_start)

    def chain(self, **options):
        episodes = [row["episode_id"] for row in outline_episodes(self.root, OUTLINE) if row["run_id"] is None]
        token = run_observer.set(lambda manifest: self.shown.append(manifest.run_id))
        try:
            chain = SeriesChain(self.root, OUTLINE, episodes, write=options.pop("write", self.write),
                                finished=lambda run: self.finished.append(run.run_id),
                                stop_asked=lambda: self.wish, known=recorded_runs(self.root, OUTLINE), **options)
        finally:
            run_observer.reset(token)
        return chain.run()

    def at(self, episode, stage, point="begins"):
        return self.events.index((episode, stage, point))


class OverlapTests(ChainCase):
    def test_one_episode_is_reviewed_while_the_next_is_written_and_the_one_after_it_prepared(self):
        """Each stage below waits for work of a later episode: without the overlap the chain would never end."""
        self.on = {("ep_001", "review"): self.waits_for("ep_002", "story"),
                   ("ep_002", "story"): self.waits_for("ep_003", "teaching"),
                   ("ep_002", "review"): self.waits_for("ep_003", "story"),
                   ("ep_003", "review"): self.waits_for("ep_004", "story")}
        last, stopped = self.chain()
        self.assertEqual((last.run_id, last.status, stopped), ("run_ep_004", "completed", False))
        for before, after in zip(self.episodes, self.episodes[1:]):
            with self.subTest(after=after):
                self.assertGreater(self.at(after, "teaching"), self.at(before, "teaching", "ends"))
                self.assertGreater(self.at(after, "story"), self.at(before, "story", "ends"),
                                   "an episode is written once the one before it has its draft")
                self.assertGreater(self.at(after, "review"), self.at(before, "publish", "ends"),
                                   "an episode is reviewed once the one before it is published")
        self.assertGreater(self.at("ep_004", "teaching"), self.at("ep_001", "publish", "ends"),
                           "no more than three runs are open at once")
        self.assertEqual(self.finished, [f"run_{episode}" for episode in self.episodes], "each published one, in order")
        self.assertEqual(json.loads((self.root / "runs/latest.json").read_text(encoding="utf-8")), {"run_id": "run_ep_004"})
        self.assertEqual(series_state(self.root)["runs"], [])

    def test_the_job_shows_the_run_whose_turn_it_is_and_the_others_beside_it(self):
        beside = []

        def look():
            self.waits_for("ep_002", "story")()
            state = series_state(self.root)
            beside.append([(row["episode"], row["run_id"]) for row in state["runs"]])
            beside.append({row["episode"]: row["state"] for row in state["runs"]}["ep_002"])
            beside.append(json.loads((self.root / "runs/latest.json").read_text(encoding="utf-8"))["run_id"])
        self.on = {("ep_001", "review"): look}
        self.plan("ep_001", "ep_002")
        self.chain()
        self.assertEqual(beside, [[("ep_001", "run_ep_001"), ("ep_002", "run_ep_002")], "writing", "run_ep_001"])
        first_of_second = self.shown.index("run_ep_002")
        self.assertEqual(set(self.shown[:first_of_second]), {"run_ep_001"})
        self.assertEqual(set(self.shown[first_of_second:]), {"run_ep_002"}, "the job never goes back")

    def test_the_project_stays_locked_until_every_run_has_ended(self):
        def locked():
            with self.assertRaises(AppError) as busy:
                with project_lock(self.root):
                    pass
            self.assertEqual(busy.exception.code, "project_busy")
        self.on = {(episode, "review"): locked for episode in self.episodes}
        last, _ = self.chain()
        self.assertEqual(last.status, "completed", {k: v.error for k, v in last.stages.items() if v.error})
        with project_lock(self.root):
            pass

    def test_asked_to_stop_the_series_ends_with_the_episode_and_the_next_job_goes_on_where_it_was(self):
        def ask():
            self.waits_for("ep_002", "story")()
            self.wish = True
        self.on = {("ep_001", "review"): ask, ("ep_002", "story"): self.waits_for("ep_001", "publish")}
        last, stopped = self.chain()
        self.assertEqual((last.run_id, last.status, stopped), ("run_ep_001", "completed", True))
        self.assertNotIn(("ep_002", "review", "begins"), self.events, "no later run begins another stage")
        self.assertNotIn(("ep_003", "story", "begins"), self.events)
        self.assertIn(("ep_002", "story", "ends"), self.events, "the step it was in is finished and kept")
        ahead = RunManifest.model_validate(read_yaml(manifest_path(self.root, "run_ep_002")))
        self.assertEqual((ahead.status, ahead.stages["story"].status, ahead.stages["review"].status),
                         ("pending", "completed", "pending"))
        self.assertEqual(recorded_runs(self.root, OUTLINE)["ep_002"], "run_ep_002")
        self.assertEqual({row["state"] for row in series_state(self.root)["runs"]}, {"stopped"})
        self.assertEqual(recorded_runs(self.root, "run_other"), {}, "another outline's series has none")
        # The next job of the series: what was done is not done again.
        self.wish, self.on, before = False, {}, len(self.events)
        last, stopped = self.chain()
        self.assertEqual((last.run_id, stopped), ("run_ep_004", False))
        self.assertNotIn(("ep_002", "story", "begins"), self.events[before:])
        self.assertIn(("ep_002", "review", "begins"), self.events[before:])
        self.assertEqual(self.finished, [f"run_{episode}" for episode in self.episodes])

    def test_a_wish_taken_back_in_time_changes_nothing(self):
        def ask():
            self.waits_for("ep_002", "teaching")()
            self.wish = True

        def withdraw():
            self.wish = False
        self.on = {("ep_001", "story"): ask, ("ep_001", "publish"): withdraw}
        last, stopped = self.chain()
        self.assertEqual((last.run_id, stopped), ("run_ep_004", False))

    def test_a_run_that_stops_ends_the_series_there_and_its_resume_takes_the_others_with_it(self):
        def refuse():
            self.waits_for("ep_002", "story")()
            raise AppError("Einwände.", code="script_review_failed", status="blocked")
        self.on = {("ep_001", "review"): refuse}
        last, stopped = self.chain()
        self.assertEqual((last.run_id, last.status, stopped), ("run_ep_001", "blocked", False))
        self.assertEqual(self.finished, [])
        self.assertIn(("ep_002", "story", "ends"), self.events)
        self.assertNotIn(("ep_002", "review", "begins"), self.events, "nothing is published past a stopped episode")
        self.assertEqual(json.loads((self.root / "runs/latest.json").read_text(encoding="utf-8")), {"run_id": "run_ep_001"})
        self.assertEqual(list(dict.fromkeys(self.shown))[:2], ["run_ep_001", "run_ep_002"],
                         "while a run ahead finishes its step the job shows that")
        self.on, before = {}, len(self.events)
        last, _ = self.chain(resumed="ep_001", reusable=lambda run_id: True)
        self.assertEqual(last.run_id, "run_ep_004")
        self.assertEqual([event for event in self.events[before:] if event[1] == "story"],
                         [(episode, "story", point) for episode in ("ep_003", "ep_004") for point in ("begins", "ends")])

    def test_a_run_ahead_that_stops_lets_the_episode_before_it_finish(self):
        def fail():
            raise AppError("Kontingent.", code="quota", status="waiting_for_quota")
        self.on = {("ep_002", "teaching"): fail, ("ep_001", "review"): self.waits_for("ep_002", "teaching")}
        last, _ = self.chain()
        self.assertEqual(self.finished, ["run_ep_001"])
        self.assertEqual((last.run_id, last.status), ("run_ep_002", "waiting_for_quota"), "the job waits for the quota")
        self.assertNotIn(("ep_003", "teaching", "begins"), self.events)

    def test_an_error_outside_the_stages_reaches_the_job_once_it_is_that_episodes_turn(self):
        def write(episode, run_id, place):
            if episode == "ep_002":
                raise AppError("Recherche geändert.", code="inputs_changed", status="blocked")
            return self.write(episode, run_id, place)
        with self.assertRaises(AppError) as raised:
            self.chain(write=write)
        self.assertEqual(raised.exception.code, "inputs_changed")
        self.assertEqual(self.finished, ["run_ep_001"])
        with project_lock(self.root):
            pass

    def test_a_run_begun_ahead_starts_over_when_its_inputs_changed_and_a_resumed_one_says_so(self):
        self.wish = True
        self.on = {("ep_001", "teaching"): lambda: None}
        write_json(self.root / STATE, {"outline": OUTLINE, "runs": [
            {"episode": "ep_001", "run_id": "run_begun", "state": "stopped"}]})
        begun = self.root / "runs/run_begun"
        write_yaml(begun / "run_manifest.yaml", RunManifest(run_id="run_begun", kind="script", project_hash="p",
                                                            input_hash="i", stages={}).model_dump(mode="json"))
        write_json(begun / "script_request.json", {"episode": "ep_001"})
        (begun / "series_plan.json").write_bytes((self.root / "runs" / OUTLINE / "series_plan.json").read_bytes())
        asked = []

        def write(episode, run_id, place):
            asked.append((episode, run_id))
            if run_id == "run_begun":
                raise AppError("Skripteingaben geändert.", code="inputs_changed", status="blocked")
            return self.write(episode, run_id, place)
        with self.assertRaises(AppError):
            self.chain(write=write, resumed="ep_001")
        self.assertEqual(asked, [("ep_001", "run_begun")])
        last, stopped = self.chain(write=write)
        self.assertEqual(asked[1:3], [("ep_001", "run_begun"), ("ep_001", None)])
        self.assertEqual((last.run_id, stopped), ("run_ep_001", True))

    def test_a_worker_that_is_gone_leaves_no_run_at_work(self):
        write_json(self.root / STATE, {"outline": OUTLINE, "stopping": True, "runs": [
            {"episode": "ep_001", "run_id": "run_ep_001", "state": "reviewing"},
            {"episode": "ep_002", "run_id": "run_ep_002", "state": "writing"}]})
        self.assertEqual(leave_runs(self.root), ["run_ep_001", "run_ep_002"])
        state = series_state(self.root)
        self.assertEqual((state["stopping"], [row["state"] for row in state["runs"]]), (False, ["stopped", "stopped"]))
        (self.root / STATE).unlink()
        self.assertEqual(leave_runs(self.root), [])


class RecordedRunTests(ChainCase):
    """Which run an earlier job began is taken up again."""

    def test_a_series_started_anew_keeps_what_was_only_begun(self):
        work = self.root / "runs/run_ahead"
        write_json(work / "script_request.json", {"episode": "ep_002", "text_generation": {"provider": "auto"}})

        def left(status, minutes=None):
            write_yaml(work / "run_manifest.yaml", RunManifest(
                run_id="run_ahead", kind="script", project_hash="p", input_hash="i", status=status,
                stages={}).model_dump(mode="json"))
            write_json(work / "inputs.json", {"episode": "ep_002", **({"episode_minutes": minutes} if minutes else {})})

        def kept(**options):
            return keeps(self.root, **{"minutes": None, "choice": {"provider": "auto"}, "renew_stopped": True,
                                       **options})("run_ahead")
        for status, anew in (("pending", True), ("waiting_for_quota", True), ("blocked", False), ("failed", False)):
            with self.subTest(status=status):
                left(status)
                self.assertEqual(kept(), anew)
                self.assertTrue(kept(renew_stopped=False, choice=None), "a resumed series goes on with every one")
        left("pending")
        self.assertFalse(kept(choice={"provider": "codex_cli"}), "another model was chosen since")
        self.assertFalse(kept(minutes=35), "another length was asked for")
        left("pending", 35)
        self.assertTrue(kept(minutes=35))


class EarlierDraftTests(unittest.TestCase):
    """What an episode told after a draft is checked against once that draft is published."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.work = self.root / "runs/run_two"
        write_json(self.work / "series_plan.json", plan_of("ep_001", "ep_002").model_dump())
        self.draft = talk("ep_001", "Es waren 39 von 100.", "So wenige?", "Ja.", "Und dann?")

    def read(self):
        write_json(commands_folder(self.work / "story/ep_002") / "earlier_drafts.json", [
            {"episode_id": "ep_001", "number": 1, "title": "Titel ep_001",
             "turns": [[s.speaker_id, s.text] for s in self.draft.segments]}])

    def publish(self, *texts):
        run = self.root / "runs/run_one"
        run.mkdir(parents=True, exist_ok=True)
        (run / "series_plan.json").write_bytes((self.work / "series_plan.json").read_bytes())
        write_yaml(self.root / "episodes/ep_001/script.yaml", talk("ep_001", *texts).model_dump())
        write_json(self.root / "episodes/ep_001/latest.json", {"run_id": "run_one"})

    def test_only_the_turns_that_changed_are_named(self):
        self.assertEqual(earlier_changes(self.root, self.work, "ep_002"), [], "every earlier episode was published")
        self.read()
        self.publish("Es waren 39 von 100.", "So wenige?", "Ja.", "Und dann?")
        self.assertEqual(earlier_changes(self.root, self.work, "ep_002"), [])
        self.publish("Es waren 38 von 100.", "So wenige?", "Ja.", "Und dann?", "Dann war Schluss.")
        self.assertEqual(earlier_changes(self.root, self.work, "ep_002"), [{
            "episode": 1, "title": "Titel ep_001", "changed_turns": [
                {"before": ["host_a: Es waren 39 von 100."], "after": ["host_a: Es waren 38 von 100."]},
                {"before": [], "after": ["host_a: Dann war Schluss."]}]}])
        self.assertEqual(changed_turns([["host_a", "Eins."], ["host_b", "Zwei."]], [["host_a", "Eins."]]),
                         ([{"before": ["host_b: Zwei."], "after": []}], 0.5))

    def test_an_episode_whose_earlier_one_is_open_or_written_anew_is_not_reviewed(self):
        self.read()
        with self.assertRaises(AppError) as unpublished:
            earlier_changes(self.root, self.work, "ep_002")
        self.publish("Ein ganz", "anderer Text.", "Neu.", "Und dann?")
        with self.assertRaises(AppError) as replaced:
            earlier_changes(self.root, self.work, "ep_002")
        self.assertEqual({unpublished.exception.code, replaced.exception.code}, {"earlier_draft_unsettled"})

    def test_a_run_told_after_a_draft_that_is_written_anew_starts_over(self):
        self.assertFalse(drafts_replaced(self.root, self.work, "ep_002", {}), "it read no draft")
        self.read()
        self.assertTrue(drafts_replaced(self.root, self.work, "ep_002", {}))
        self.assertTrue(drafts_replaced(self.root, self.work, "ep_002", {"ep_001": None}), "that episode begins anew")
        path = self.root / "runs/run_one/drafts/ep_001.json"
        write_json(path, self.draft.model_dump())
        self.assertFalse(drafts_replaced(self.root, self.work, "ep_002", {"ep_001": path}))
        write_json(path, talk("ep_001", "Ein ganz", "anderer Text.").model_dump())
        self.assertTrue(drafts_replaced(self.root, self.work, "ep_002", {"ep_001": path}))
        self.publish("Es waren 38 von 100.", "So wenige?", "Ja.", "Und dann?")
        self.assertFalse(drafts_replaced(self.root, self.work, "ep_002", {}), "published with one turn changed")


class SeriesRunTests(fixtures.ScriptProjectCase):
    """The worker's „Alle restlichen“ through real script runs, their agent the fake CLI."""

    CHANGED = "It scores possibilities, as the published text puts it."

    def test_an_episode_is_written_after_the_draft_and_reviewed_against_what_was_published(self):
        reviews, told = [], threading.Event()

        def model(prompt, output_type, directory, **kwargs):
            payload = json.loads(prompt.splitlines()[-1]) if output_type is not SeriesPlan else {}
            if output_type is StoryCritique and "ep_002" in {p.name for p in (directory.parents[1] / "story").iterdir()}:
                # The session of episode 2 is at work: only now does the review of episode 1 change a turn.
                told.set()
            value, meta = self.model(prompt, output_type, directory, **kwargs)
            if output_type is SeriesPlan:
                second = value.episodes[0].model_copy(deep=True)
                second.episode_id, second.title = "ep_002", "Further consequences"
                value.episodes.append(second)
            elif output_type is EpisodeScript:
                self.assertEqual(kwargs["prompt_version"], STORY_REPAIR_VERSION)
                value = EpisodeScript.model_validate(payload["draft"])
                value.segments[1].text = self.CHANGED
            elif output_type is ScriptReview:
                episode = payload["script"]["episode_id"]
                reviews.append((episode, kwargs["prompt_version"], prompt, payload))
                if episode == "ep_001" and len([r for r in reviews if r[0] == "ep_001"]) == 1:
                    self.assertTrue(told.wait(WAIT), "episode 2 was not written while episode 1 was reviewed")
                    value = ScriptReview.model_validate({**value.model_dump(), "issues": [
                        {"category": "grounding", "segment_ids": ["seg_002"], "reason": "Not in the source."}]})
            return value, meta
        shown = []
        token = run_observer.set(lambda manifest: shown.append(manifest.run_id))
        self.addCleanup(run_observer.reset, token)
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=model):
            outline = run_script(self.root, plan_only=True).run_id
            approve_outline(self.root, outline, outline_hash(self.root / "runs" / outline))
            shown.clear()
            result = studio_worker.write_in_order(self.root.resolve(), outline, {}, {}, {}, chain=True)
        self.assertEqual(result["run"]["status"], "completed", result["run"]["stages"])
        self.assertEqual(result["series_review"]["status"], "completed", "both episodes are reviewed together")
        rows = {row["episode_id"]: row["run_id"] for row in outline_episodes(self.root, outline)}
        self.assertEqual(shown[-1], result["series_review"]["run_id"])
        self.assertEqual(list(dict.fromkeys(shown))[:2], [rows["ep_001"], rows["ep_002"]])
        published = read_yaml(self.root / "episodes/ep_001/script.yaml")
        self.assertEqual(published["segments"][1]["text"], self.CHANGED)
        # Episode 2 read the draft and its review is told which turn the listeners hear otherwise.
        work = self.root / "runs" / rows["ep_002"]
        said = fixtures.example_script().segments[1].text
        self.assertIn(said, (work / "story/ep_002/earlier/ep_001.md").read_text(encoding="utf-8"))
        self.assertEqual([row["episode_id"] for row in drafts_read(work, "ep_002")], ["ep_001"])
        _, version, prompt, payload = next(row for row in reviews if row[0] == "ep_002")
        self.assertEqual(payload["earlier_changes"], [{"episode": 1, "title": published["title"], "changed_turns": [
            {"before": [f"host_b: {said}"], "after": [f"host_b: {self.CHANGED}"]}]}])
        self.assertTrue(version.endswith(EARLIER_SUFFIX), version)
        self.assertIn("Nobody heard the before text", prompt)
        for episode, version, prompt, payload in reviews:
            if episode == "ep_001":
                self.assertNotIn("earlier_changes", payload)
                self.assertNotIn(EARLIER_SUFFIX, version)
                self.assertNotIn("Nobody heard the before text", prompt)
        self.assertEqual(len([call for call in self.calls if call is SeriesReview]), 1)
        # A resume of the finished run reuses its verdict, which knew those changes.
        with patch("podcast_automate.scripting.CodexAdapter.structured", side_effect=AssertionError("no call")):
            self.assertEqual(run_script(self.root, resume=True, run_id=rows["ep_002"]).status, "completed")


if __name__ == "__main__":
    unittest.main()
