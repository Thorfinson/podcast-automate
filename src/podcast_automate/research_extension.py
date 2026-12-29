"""A research run that extends a finished one by the focus questions added to the brief since (D-292).

A changed brief needs a new research run, and until this module a new run could reuse stored sources but no answer:
two questions added to a finished series would have researched its 34 answered sub-questions again. An extension is a
run of its own, and the finished run stays as it is. It takes that run's verified answers and every source over,
searches, plans and answers only the added focus questions, and then judges the whole again as a follow-up round.

What makes a finished run extensible is checked once, at the start (``extension_of``): the brief differs only by focus
questions added after the ones it had, so every earlier requirement keeps its id and every answer its brief, and the
run's dossier is the sum of its answers (prompt generation 3 and later). ``research_request.json`` keeps the result as
``extends``; it is part of the run's input hash.

The run then differs from any other in four places: the discovery (``search_brief``, ``merged_discovery``), the
retrieval (``carry_sources``), the plan and the ledger it starts from (``ExtensionMixin``), and what counts against its
limits: only its own sub-questions, sources and calls.
"""
from __future__ import annotations

import shutil

from .errors import AppError
from .evidence_models import EVIDENCE_VERSION
from .models import RunManifest
from .question_budget import run_timings
from .question_dependencies import ordered_tasks
from .question_scope import pending_task
from .question_sources import inherit_attempts, source_identity
from .question_synthesis import ASSEMBLED_GENERATION
from .research_ledger import VERSION, check_sources, load_index, read_value
from .research_models import ResearchDiscovery, SourceIndex
from .research_quality import quality_brief, requirements_for
from .research_tasks import QuestionPlan
from .runner import manifest_path
from .sources import read_as
from .storage import bound_brief, digest, file_hash, inside, project_hash, read_optional_json, read_yaml, write_json

# requirements_for numbers the central question first. A synthesis that answers it takes the added answers up.
CENTRAL_REQUIREMENT = "rq_001"

# What the new ledger takes over from the finished one beside the plan and the answers: what each audit round judged and
# left as a limit, so the next assessment is a follow-up (question_synthesis.follow_up_scope), and the works provided.
CARRIED = ("prompt_generation", "migration", "gaps", "gap_probes", "objections", "closed_objections", "noted_objections",
           "disputed_objections", "review_disagreements", "accepted_gap_objections", "objection_outcomes",
           "assessed_round", "assessed_answers", "provided_works", "rebuilds")


def added_requirements(config, snapshot, recorded_hash):
    """The requirements the brief gained since a run started, when that is all that changed: focus questions after the
    ones it had. ``snapshot`` is the run's ``project_snapshot.yaml``, ``recorded_hash`` its ``project_hash``. Empty
    when nothing was added, and when anything else of the brief changed: the earlier answers were researched and judged
    for another brief then."""
    earlier = list((snapshot or {}).get("focus_questions") or [])
    if len(config.focus_questions) <= len(earlier) or config.focus_questions[:len(earlier)] != earlier:
        return []
    before = bound_brief(config.model_copy(update={"focus_questions": earlier}), snapshot, "research")
    if project_hash(before) != recorded_hash:
        return []
    return requirements_for(config)[len(requirements_for(before)):]


def offer(root, config):
    """What the Studio offers once focus questions were added to a researched brief: the finished run, the added
    questions and how many answered ones stay. None when there is nothing to extend. The full check is the start's
    (extension_of); this one reads small files only, and none beyond the snapshot while the brief is unchanged."""
    run_id = (read_optional_json(root / "research/latest.json", {}) or {}).get("run_id")
    if not isinstance(run_id, str):
        return None
    try:
        path = manifest_path(root, run_id)
        manifest = read_yaml(path)
        added = added_requirements(config, read_yaml(path.parent / "project_snapshot.yaml"), manifest.get("project_hash"))
    except (AppError, OSError, ValueError):
        return None
    if not added or manifest.get("status") != "completed" or generation_of(path.parent) < ASSEMBLED_GENERATION:
        return None
    ledger = read_optional_json(path.parent / "research_questions.json", {}) or {}
    return {"run_id": run_id, "questions": [row["question"] for row in added], "answered": int(ledger.get("closed") or 0)}


def generation_of(work):
    saved = read_optional_json(work / "question_research/plan_generation.json", {}) or {}
    value = saved.get("prompt_generation") if isinstance(saved, dict) else None
    return value if isinstance(value, int) else 1


def extension_of(root, config, run_id):
    """What a new run that extends ``run_id`` is bound to (``extends`` of its request and inputs), or an AppError that
    says why that run cannot be extended."""
    path = manifest_path(root, run_id)
    manifest = RunManifest.model_validate(read_yaml(path))
    state_path = path.parent / "question_research/state.json"
    if manifest.kind != "research" or manifest.status != "completed" or not state_path.exists():
        raise AppError("Nachtragen lässt sich nur zu einem abgeschlossenen Recherchelauf.",
                       code="extension_run_unsuitable", status="blocked")
    state = read_value(state_path)
    if (state.get("version") != VERSION or state.get("evidence_version") != EVIDENCE_VERSION or state["phase"] != "completed"
            or int(state.get("prompt_generation", 1)) < ASSEMBLED_GENERATION):
        raise AppError("Dieser Recherchelauf stammt aus einer früheren Programmversion; seine Antworten lassen sich nicht "
                       "übernehmen. Eine neue Recherche kann seine Quellen als Startbibliothek nutzen.",
                       code="extension_run_unsuitable", status="blocked")
    added = added_requirements(config, read_yaml(path.parent / "project_snapshot.yaml"), manifest.project_hash)
    if not added:
        raise AppError("Ein Nachtrag braucht neue Leitfragen am Ende der bisherigen und sonst dieselbe Vorgabe wie der "
                       "Recherchelauf. Für jede andere Änderung eine neue Recherche starten.",
                       code="extension_brief_changed", status="blocked")
    extends = {"run_id": manifest.run_id, "requirement_ids": [row["id"] for row in added], "state_hash": digest(state)}
    if config.local_sources:
        # The brief names a local source by its path only. The run would keep the text the finished one read, and no
        # script could be written from it: a script run refuses such a file by the same rule (scripting.load_research).
        read = extended_index(root, extends).sources
        changed = [value for value in config.local_sources if read_as(read, (root / value).resolve()) is None]
        if changed:
            raise AppError("Lokale Quelle seit der Recherche geändert oder nicht eingelesen: " + ", ".join(changed) +
                           ". Für einen Nachtrag die gelesene Fassung zurücklegen, sonst eine neue Recherche starten.",
                           code="extension_brief_changed", status="blocked")
    return extends


def extended_work(root, extends):
    return manifest_path(root, extends["run_id"]).parent


def extended_state(root, extends):
    """The finished run's ledger, exactly as it was when this run started."""
    state = read_value(extended_work(root, extends) / "question_research/state.json")
    if digest(state) != extends["state_hash"]:
        raise AppError("Der Recherchelauf, zu dem nachgetragen wird, hat sich geändert.", code="inputs_changed", status="blocked")
    return state


def added_rows(config, extends):
    return [row for row in requirements_for(config) if row["id"] in set(extends["requirement_ids"])]


def search_brief(brief, config, extends):
    """The discovery's brief for an extension: the added focus questions as its only requirements, and the earlier
    ones by name, so the search does not repeat them."""
    added = added_rows(config, extends)
    known = {row["question"] for row in added}
    return {**brief, "focus_questions": [row["question"] for row in added], "requirements": added,
            "answered_focus_questions": [question for question in config.focus_questions if question not in known]}


def merged_discovery(earlier, found):
    """The finished run's questions and sources with the added search's. An id the earlier questions already use gets a
    suffix of its own, since the plan and the dossier's coverage name questions by id."""
    known = {question.id for question in earlier.questions}
    questions = []
    for question in found.questions:
        identifier, number = question.id, 2
        while identifier in known:
            identifier, number = f"{question.id}_{number}", number + 1
        known.add(identifier)
        questions.append(question.model_copy(update={"id": identifier}))
    urls = {candidate.url for candidate in earlier.candidates}
    return ResearchDiscovery(topic=earlier.topic, questions=[*earlier.questions, *questions],
                             candidates=[*earlier.candidates, *(c for c in found.candidates if c.url not in urls)],
                             limitations=list(dict.fromkeys([*earlier.limitations, *found.limitations])))


def extended_index(root, extends):
    """The finished run's sources, checked against their saved hashes."""
    signature = extended_state(root, extends)["index_hash"]
    index = load_index(root, extended_work(root, extends) / "question_research/indexes" / f"{signature}.json")
    if digest(index.model_dump()) != signature:
        raise AppError("Quellenindex passt nicht zum Recherchestand.", code="invalid_source_snapshot", status="blocked")
    check_sources(root, index)
    return index


def carry_sources(root, extends, run_id):
    """Copy every source of the finished run into this one, text for text: the answers cite its sections by id. The run
    then owns its sources like any other, also as a starting library or for a new version of the project. Repeated on a
    resume, it copies only what is missing. An address the finished run only left out for its source limit may be read
    now. Returns the index and the files it holds."""
    index = extended_index(root, extends)
    sources, files = [], []
    for source in index.sources:
        stored = inside(root, source.raw_path)
        raw = root / "sources/raw" / run_id / stored.name
        if not raw.is_file() or file_hash(raw) != source.raw_hash:
            raw.parent.mkdir(parents=True, exist_ok=True)
            pending = raw.with_name(raw.name + ".pending")
            shutil.copyfile(stored, pending)
            pending.replace(raw)
        document = source.model_copy(update={"raw_path": raw.relative_to(root).as_posix()})
        processed = root / "sources/processed" / run_id / f"{source.id}.json"
        write_json(processed, document.model_dump(mode="json"))
        sources.append(document)
        files += [processed, raw]
    return SourceIndex(sources=sources, failures=[f for f in index.failures if f.get("code") != "source_limit"]), files


def extended_attempts(root, extends):
    path = extended_work(root, extends) / "question_research/source_attempts.json"
    return set(read_value(path)) if path.exists() else set()


def tried_addresses(root, extends, index):
    """Every address the finished run read, was refused or loaded without use, as the retrieval compares them."""
    return {*extended_attempts(root, extends), *(source_identity(value) for value in
            [*(url for source in index.sources for url in (source.url, source.final_url) if url),
             *(failure["source"] for failure in index.failures)])}


def inherited_addresses(root, extends, index):
    """What this run's source limit does not count: every address the finished run tried, and the files it read, under
    the path ``index`` has for their copies (question_sources.restore_attempts names a file by its path)."""
    earlier = {source.id for source in extended_index(root, extends).sources}
    return {*extended_attempts(root, extends),
            *(source_identity(source.url or source.raw_path) for source in index.sources if source.id in earlier)}


class ExtensionMixin:
    """How the question workflow plans and joins the added sub-questions; every method but ``earlier_tasks`` is only
    used in a run with ``extends``."""

    def extended_ledger(self):
        """The finished run's ledger, read and checked once per process: it holds every answer."""
        if self.extended is None:
            self.extended = extended_state(self.root, self.extends)
        return self.extended

    def earlier_tasks(self):
        """The plan entries of the sub-questions the extended run answered; empty in every other run."""
        if not self.extends:
            return []
        if self.state is None:
            return self.extended_ledger()["plan"]["tasks"]
        earlier = set(self.state["extends"]["task_ids"])
        return [spec for spec in self.state["plan"]["tasks"] if spec["id"] in earlier]

    def plan_brief(self):
        """The brief the plan covers: in an extension with the added requirements only."""
        brief = quality_brief(self.config)
        if self.extends:
            brief["requirements"] = added_rows(self.config, self.extends)
        return brief

    def added_discovery(self, discovery):
        """The discovery with the added questions only."""
        earlier = (set(self.state["extends"]["question_ids"]) if self.state else
                   {question["id"] for question in self.extended_ledger()["discovery"]["questions"]})
        return discovery.model_copy(update={"questions": [q for q in discovery.questions if q.id not in earlier]})

    def begin_extension(self, discovery, index, binding):
        """Plan the added focus questions and write the ledger this run starts from: the finished run's plan, answers
        and audit record with the new sub-questions beside them, in an audit round of its own. The caller then opens it
        like the ledger of a resumed run, which checks every answer taken over under today's rules."""
        from .question_research import MAX_REOPENINGS, MAX_STEPS, MAX_WEB_ATTEMPTS
        earlier = self.extended_ledger()
        folder = extended_work(self.root, self.extends) / "question_research"
        write_json(self.folder / "plan_generation.json", {"prompt_generation": earlier["prompt_generation"]})
        self.timings = run_timings(self.work)
        self.progress("Neue Leitfragen werden in überprüfbare Rechercheaufgaben aufgeteilt")
        planning_budget = self.planning_allowance(self.folder / "planning_budget.json")
        plan, groups, note = self.plan_tasks(self.added_discovery(discovery), None, {}, planning_budget,
                                             generation=earlier["prompt_generation"])
        # The round the follow-up assessment builds on (previous_assessment).
        for number in range(int(earlier["audit_round"]), -1, -1):
            names = [name for name in ("assessment_merged.json", "assessment.json")
                     if (folder / "synthesis" / f"audit_{number:02d}" / name).exists()]
            if names:
                target = self.folder / "synthesis" / f"audit_{number:02d}"
                target.mkdir(parents=True, exist_ok=True)
                for name in names:
                    shutil.copyfile(folder / "synthesis" / f"audit_{number:02d}" / name, target / name)
                break
        inherit_attempts(self.folder, inherited_addresses(self.root, self.extends, index))
        carried = {key: earlier[key] for key in CARRIED if key in earlier}
        for objection in carried.get("objections", {}).values():
            # An objection the finished run ended with is open again: the next audit closes it or leaves it on record.
            if objection.get("status") == "residual":
                objection["status"] = "open"
        self.state = {"version": VERSION, "input_hash": binding, "evidence_version": EVIDENCE_VERSION, **carried,
                      "discovery": discovery.model_dump(), "seed_dossier": None, "phase": "questions",
                      "audit_round": int(earlier["audit_round"]) + 1,
                      "plan": earlier["plan"], "tasks": earlier["tasks"], "task_groups": earlier.get("task_groups", {}),
                      "extends": {"run_id": self.extends["run_id"], "requirement_ids": self.extends["requirement_ids"],
                                  "task_ids": [spec["id"] for spec in earlier["plan"]["tasks"]],
                                  "question_ids": [q["id"] for q in earlier["discovery"]["questions"]]},
                      "limits": {"steps_per_question": MAX_STEPS, "web_attempts": MAX_WEB_ATTEMPTS,
                                 "reopenings": MAX_REOPENINGS},
                      "active_tasks": [], "call_timings": self.timings, "plan_caps": [], "plan_revisions": [],
                      **({"scope_unresolved": note} if note else {}),
                      **({"content_cap": planning_budget["content_cap"]} if planning_budget.get("content_cap") else {})}
        self.join_plan(plan, groups)
        self.set_index(index)
        self.load_attempts()
        self.project_plan()
        self.state["phase"] = "questions" if self.plan_gate is None else "awaiting_plan_approval"
        self.save(f"Nachtrag geplant: {len(plan.tasks)} neue Teilfragen; die geprüften Antworten bleiben")

    def join_plan(self, plan, groups):
        """The ledger's plan becomes the earlier sub-questions with ``plan``'s; an earlier cut of the added ones goes.

        An earlier synthesis that answers the central question builds on the added answers too. Its own answer stays
        verified until they have their results; recheck_dependents then sends it back to take them up, as it does with
        any answer whose prerequisites changed (question_dependencies.outdated_dependents)."""
        earlier = [dict(spec) for spec in self.earlier_tasks()]
        kept = {spec["id"] for spec in earlier}
        added = [task.id for task in plan.tasks]
        for spec in earlier:
            own = [identifier for identifier in spec.get("depends_on", []) if identifier in kept]
            joins = spec["kind"] == "synthesis" and CENTRAL_REQUIREMENT in spec["requirement_ids"]
            spec["depends_on"] = [*own, *(added if joins else [])]
        merged = QuestionPlan.model_validate({"tasks": [*earlier, *(task.model_dump() for task in plan.tasks)]})
        ordered_tasks(merged.tasks)
        rows = self.state["tasks"]
        self.state.update(plan=merged.model_dump(), dirty_tasks=added, active_tasks=[],
                          tasks={**{task_id: rows[task_id] for task_id in rows if task_id in kept},
                                 **{task_id: pending_task() for task_id in added}},
                          task_groups={**{key: value for key, value in self.state.get("task_groups", {}).items()
                                          if set(value) <= kept}, **groups})
