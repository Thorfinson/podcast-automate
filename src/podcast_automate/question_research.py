"""Question-driven research with explicit reading, durable answers and bounded recovery.

``QuestionResearch`` owns the checksummed ledger in ``runs/<run_id>/question_research/state.json``
and drives two phases that live in their own modules: per-task answering
(:mod:`question_answering`) and synthesis with audit (:mod:`question_synthesis`).

State layout (all JSON-serialisable):

- ``plan``: the fixed ``QuestionPlan``; ``tasks``: one row per task id as created by
  ``question_scope.pending_task`` (status, step, read_refs, answer, feedback, reopenings, ...).
- ``phase``: ``awaiting_plan_approval`` (only with a plan gate) → ``questions`` → ``synthesis`` →
  ``audit`` → ``completed``, or ``blocked``.
- ``call_timings``: wall-clock seconds per answered call with the task it served; ``plan_caps`` and
  ``plan_revisions``: the task caps an approval asked for and the plans made under them.
- ``active_tasks``: the tasks being answered right now, in plan order; several when the project's
  text execution is ``parallel`` and independent tasks run side by side.
- ``seed_dossier``/``dirty_tasks``/``finding_owners``: which findings a later batch may edit.
- ``objections``: audit objections keyed by a stable id, closed only by a passing audit.
- ``scope_unresolved`` (optional): the second scope pass still split a larger share of the plan; its note goes
  with the plan to the plan gate (plan_tasks).
- ``extends`` (optional): the finished run this one adds sub-questions to, with the ids of the tasks, discovery
  questions and requirements that were added or taken over (research_extension).
- ``accepted_gap`` on a task row: the user's explicit approval to finish without that task. The
  dossier then records the gap; objections that only concern accepted gaps no longer block. A synthesis
  that depends on it goes on without it and names it; any other dependent stays blocked.

Concurrency: with ``workers > 1`` the task loop runs independent tasks in a thread pool. One
re-entrant lock guards the ledger: a worker holds it whenever it is not inside a model call (row
edits, ``save``, timings, gap probes, source attempts, the progress callback) and steps out of it
only for the call itself (``generate``). Workers mutate only their own row; a failure in one worker
stops the others at their next step boundary, the state is saved, and the first error is raised.
"""
from __future__ import annotations

import json
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import copy_context

from .content_text import catalog_label, text as wording
from .editorial import TERMINOLOGY, TEACHING_SCOPE
from .errors import AppError
from .evidence_models import EVIDENCE_VERSION
from .prompts import instructions
from .question_answering import (ACCESS_GAP_READER, STORY_GENERATION, TaskResearchMixin, answer_errors, read_context,
                                 review_passes)
from .trial import plan_cap
from .question_budget import (SOURCE_LABELS, affordable_tasks, budget_projection, content_tasks,
                              expected_calls_per_task, plan_projection, plan_review_message, run_timings)
from .question_dependencies import (JOINED_FEEDBACK, changed_prerequisites, gatekeepers, ordered_tasks, outdated_dependents,
                                    prerequisite_met, prerequisite_refs, revalidate)
from .question_scope import SCOPE_INSTRUCTIONS, QuestionScopeReview, pending_task, scoped_plan
from .question_sources import inherited_attempts, restore_attempts
from .question_synthesis import PROMPT_GENERATION, SynthesisMixin
from .research_dates import research_day
from .research_evidence import support_errors
from .research_extension import ExtensionMixin
from .research_gap_probe import coverage_terms, gap_id, probe
from .research_ledger import (CALL_VERSION, VERSION, bootstrap_legacy, check_sources, load_index, public_ledger,
                              read_value, reopenable, save_index, save_value)
from .research_advisor import (ADVICE_VERSION, BlockAdvice, advice_history, advice_request, automatic_retry, block_key,
                               retry_feedback)
from .research_models import ResearchDiscovery, ResearchDossier
from .research_patches import cached_call, retire_stale_receipt
from .research_quality import quality_brief, requirements_for
from .research_reader import SourceReader
from .research_tasks import AnswerReview, QuestionAnswer, QuestionPlan
from . import provided_works
from .models import now
from .sources import import_source, load_library
from .storage import atomic_text, digest, inside, read_optional_json, read_text, write_json

__all__ = ["QuestionResearch", "run_question_research", "validate_plan", "answer_errors", "review_passes",
           "read_context", "MAX_STEPS", "MAX_WEB_ATTEMPTS", "MAX_REOPENINGS"]

# Steps per working pass on a sub-question, bound into a run's state at its start (D-171: 15 since 2026-10-08; Haiku
# needed a median of 5 to 7.5 steps per passed answer against Sonnet's 3 to 5, and with ten a pass often ended
# before the rework of a rejected answer; runs started earlier keep their 10).
MAX_STEPS = 15
MAX_WEB_ATTEMPTS = 2
MAX_REOPENINGS = 2


def validate_plan(plan, config, discovery, dossier, gaps, *, added=None, taken=()):
    """``added``: the requirement ids a plan covers that only adds to an answered one (research_extension), and
    ``taken`` the ids of the sub-questions already there. That plan need not carry the series goal's aims again."""
    ordered_tasks(plan.tasks)
    requirements = {r["id"] for r in requirements_for(config)} if added is None else set(added)
    questions = {q.id for q in discovery.questions}
    finding_ids = {f.id for f in dossier.findings} if dossier else set()
    if len({t.id for t in plan.tasks}) != len(plan.tasks):
        raise AppError("Doppelte Recherchefragen im Arbeitsplan.", code="invalid_question_plan", status="blocked")
    reused = sorted({t.id for t in plan.tasks} & set(taken))
    if reused:
        raise AppError("Diese Kennungen tragen schon beantwortete Teilfragen; neue Teilfragen brauchen eigene: "
                       + ", ".join(reused) + ".", code="invalid_question_plan", status="blocked")
    for field, expected in (("requirement_ids", requirements), ("question_ids", questions), ("gap_ids", set(gaps))):
        actual = {value for task in plan.tasks for value in getattr(task, field)}
        if actual != expected:
            raise AppError("Der Rechercheplan muss alle vereinbarten Leitfragen und bestehenden Lücken zuordnen.",
                           code="invalid_question_plan", status="blocked")
    if any(not set(t.finding_ids) <= finding_ids for t in plan.tasks):
        raise AppError("Rechercheplan verweist auf unbekannte Befunde.", code="invalid_question_plan", status="blocked")
    check_aims(plan, config, weigh_goal=added is None)


def check_aims(plan, config, *, weigh_goal=True):
    """An explain task names the works to read; a series meant mainly to explain or to apply gets tasks that do so
    (2026-09-30: all 18 questions of both series were planned as evidence audits)."""
    unnamed = [t.id for t in plan.tasks if t.aim == "explain" and not t.primary_works]
    if unnamed:
        raise AppError("Erklär-Aufgaben nennen die Werke, aus denen die Theorie erklärt wird (primary_works): "
                       + ", ".join(unnamed) + ".", code="invalid_question_plan", status="blocked")
    goal = (config.series_goal or {}) if weigh_goal else {}
    for aim, weight, name in (("explain", goal.get("understand", 0), "zu erklären"),
                              ("build", goal.get("apply", 0), "praktisch anzuwenden")):
        if weight >= 2 and not any(t.aim == aim for t in plan.tasks):
            raise AppError(f"Die Serie soll vor allem {name}; der Plan braucht dafür Aufgaben mit aim={aim}.",
                           code="invalid_question_plan", status="blocked")


def scope_note(splits, reviewed, candidate, adopted, limit):
    """The record of a second scope pass that still split a larger share of the plan, as the ledger keeps it
    (``scope_unresolved``) and the plan gate shows it."""
    names = ", ".join(sorted(splits))
    text = (f"Die Umfangsprüfung hat im zweiten Durchgang noch {len(splits)} von {len(reviewed.tasks)} Teilfragen "
            f"weiter aufgeteilt ({names}). " +
            ("Diese Aufteilung ist übernommen; die neuen Teilfragen wurden nicht noch einmal geprüft." if adopted else
             f"Sie hätte die Obergrenze von {limit} Teilfragen überschritten und ist nicht übernommen; der Plan steht "
             "wie nach dem ersten Durchgang.") +
            " Vor der Freigabe den Zuschnitt prüfen und bei Bedarf eine Obergrenze setzen.")
    return {"split_tasks": sorted(splits), "reviewed_tasks": len(reviewed.tasks), "adopted": adopted,
            "tasks": len(candidate.tasks) if adopted else len(reviewed.tasks), "note": text}


def _gaps(dossier, migration):
    texts = list(dossier.open_questions) if dossier else []
    if dossier:
        texts.extend(c.gap for c in dossier.coverage if c.gap)
    texts.extend(i["reason"] for i in (migration.get("last_review") or {}).get("issues", []))
    return {gap_id(text): text for text in dict.fromkeys(texts)}


def render_question_ledger(public, budget, phase, lookup, *, language):
    """research_questions.md (research/questions.md): the public ledger with the budget projection, its fixed words in
    the podcast's content language (D-153). The questions, answers and the run's activity keep their own words, and
    research_questions.json, which code reads, is unchanged. ``lookup`` is the reader's reference -> (source, _,
    section)."""
    say = lambda key, **values: wording(language, key, **values)
    source_key = budget.get("expected_calls_source") if budget.get("expected_calls_source") in SOURCE_LABELS else "default"
    estimate = catalog_label(language, "call_source", source_key) or SOURCE_LABELS[source_key]
    lines = [f"# {say('rq_title')}", "", say("rq_closed", closed=public["closed"], total=public["total"]), ""]
    if public["accepted"]:
        lines += [say("rq_accepted", accepted=public["accepted"]), ""]
    if phase == "awaiting_plan_approval":
        lines += [say("rq_awaiting"), ""]
    lines += [say("rq_budget", minimum=budget["minimum_remaining_calls"], closing=budget["closing_calls"],
                  remaining=budget["remaining"], expected=budget["expected_remaining_calls"],
                  per_task=budget["expected_calls_per_task"], source=estimate), ""]
    for row in public["questions"]:
        status = row["status"] + (say("rq_accepted_gap") if row["accepted_gap"] else "")
        lines += [f"## {row['question']}", "", say("rq_status", status=status), "", row["answer"] or row["activity"], ""]
        lines += [f"- {say('rq_criterion', criterion=c)}" for c in row["acceptance"]]
        if row["reason"]:
            lines += ["", row["reason"]]
        for finding in row["findings"]:
            lines += ["", finding["statement"]]
            for evidence in finding["evidence"]:
                source, _, section = lookup[evidence["reference"]]
                lines += [f"- [{source.title.replace('[', '').replace(']', '')}]({source.final_url})"
                          + (say("dossier_page", page=section.page) if section.page else "")]
        lines += [""]
    return "\n".join(lines)


class QuestionResearch(TaskResearchMixin, SynthesisMixin, ExtensionMixin):
    def __init__(self, root, work, config, invoke, progress, *, limits=None, accepted=None, retries=None, access_gaps=None,
                 disputes=None, residual=None, plan_gate=None, workers=1, advisor=False):
        self.root, self.work, self.config, self.invoke, self.progress = root, work, config, invoke, progress
        # An earlier run's stored sources, reused instead of downloaded when a search picks them (sources.load_library).
        request = read_optional_json(work / "research_request.json", {}) or {}
        self.library = load_library(root, request.get("seed_corpus"))
        # The finished run this one adds focus questions to, and its ledger once read (research_extension); None else.
        self.extends, self.extended = request.get("extends"), None
        # Whether a blocked question gets the advisor's second opinion before the run stops (research_advisor).
        self.advisor = advisor
        self.folder = work / "question_research"
        self.state = None
        self.reader = None
        self.index = None
        self.attempts = None
        # How many of the attempts were the extended run's: they count against its limit, not against this run's.
        self.inherited = 0
        self.limits = limits or (lambda: self.config.research_limits)
        # Explicit gap approvals, read afresh on every pass so an approval written during a run counts.
        self.accepted = accepted or (lambda: {})
        # Explicit requests to attempt a blocked task again; each is adopted once, at the start of a resume.
        self.retries = retries or (lambda: {})
        # Criteria accepted as access gaps (run_budget.approve_criterion_gap); each reopens its blocked task once.
        self.access_gaps = access_gaps or (lambda: [])
        # The editor's side in an objection the audit disputed (run_budget.decide_review_disagreement).
        self.disputes = disputes or (lambda: {})
        # The editor's request to finish after the next audit with the remaining objections on record.
        self.residual = residual or (lambda: None)
        # ``plan_gate(projection)`` returns the valid approval of the projected plan or None. Without a
        # gate the caller has taken that decision (the CLI and Studio always pass one).
        self.plan_gate = plan_gate
        # Wall-clock seconds of this run's answered calls, kept in the ledger as ``call_timings``.
        self.timings = []
        # The call tag of every engine call; the ledger version above binds the receipts.
        self.call_version = CALL_VERSION
        # The last progress line written, so a repeated attempt can name the step it repeats.
        self.last_activity = ""
        # How many independent tasks may be answered at once; one keeps the plain sequential loop.
        self.workers = max(1, int(workers))
        # The one lock over everything shared between tasks, and the depth this thread holds it at,
        # so a worker can step out of it for a model call however deeply it is inside.
        self.lock = threading.RLock()
        self.held = threading.local()
        # Set by the first failing worker: the others finish their current call and stop at the next step.
        self.stopping = threading.Event()
        # The addresses a web search of this process is downloading right now, each with the event that ends that
        # search (question_answering.web_search).
        self.fetching = {}

    @contextmanager
    def guarded(self):
        """Hold the ledger lock; re-entrant within a thread, so nested saves and checks stay simple."""
        self.lock.acquire()
        self.held.depth = getattr(self.held, "depth", 0) + 1
        try:
            yield
        finally:
            self.held.depth -= 1
            self.lock.release()

    @contextmanager
    def unguarded(self):
        """Release the ledger lock completely for the duration of a model call, then take it back."""
        depth = getattr(self.held, "depth", 0)
        for _ in range(depth):
            self.lock.release()
        self.held.depth = 0
        try:
            yield
        finally:
            for _ in range(depth):
                self.lock.acquire()
            self.held.depth = depth

    def task_of(self, path):
        """The task a receipt path belongs to, or None for planning and closing calls."""
        tasks = self.folder / "tasks"
        return path.relative_to(tasks).parts[0] if path is not None and tasks in path.parents else None

    def ensure_budget(self, request=None):
        if self.state is None:
            return
        with self.guarded():
            projection = budget_projection(self.work, self.state, self.limits(), request, root=self.root)
            self.state["budget_projection"] = projection
            if not projection["feasible"]:
                task = self.task_of(request)
                # Only a blocked question takes the run's limit as its outcome. One still being researched kept it after
                # the limit was raised, and a later evidence block of it read as a spent budget (review 2026-11-14).
                if task and self.state["tasks"][task]["status"] == "blocked":
                    self.state["tasks"][task]["outcome"] = "budget_block"
                self.save("Das genehmigte Aufruflimit reicht nicht für die verbleibenden Fragen und Abschlussprüfungen", budget_request=request)
                raise AppError(f"Mindestens {projection['minimum_remaining_calls']} weitere Modellaufrufe erforderlich, "
                               f"aber nur {projection['remaining']} genehmigt verfügbar. "
                               "Antworten und Rechercheumfang bleiben gespeichert; ein höheres Aufruflimit muss ausdrücklich genehmigt werden.",
                               code="research_budget_insufficient", status="blocked")

    def generate(self, folder, name, prompt, schema, version, *, search=False, advisor=False):
        self.ensure_budget(folder / f"{name}.json")
        started = time.monotonic()
        # The call itself runs outside the ledger lock, so other tasks keep working meanwhile.
        with self.unguarded():
            value, metadata = self.invoke(prompt, schema, version, search=search, **({"advisor": True} if advisor else {}))
        self.record_timing(folder, name, time.monotonic() - started)
        if search:
            save_value(folder / f"{name}_metadata.json", metadata)
        return value

    def record_timing(self, folder, name, seconds):
        """One answered call's wall-clock seconds, attributed to its task for the per-task calibration."""
        with self.guarded():
            self.timings.append({"name": name, "task": self.task_of(folder), "seconds": round(seconds, 3)})
            if self.state is not None:
                self.state["call_timings"] = self.timings

    def call(self, folder, name, schema, prompt, *, search=False, validate=None, tag=""):
        """``tag`` marks a call whose prompt changed with a prompt generation (question_synthesis.PROMPT_GENERATION)."""
        return cached_call(folder, name, schema, prompt,
            lambda p, s: self.generate(folder, name, p, s, f"{self.call_version}{tag}.{name}", search=search), validate=validate,
            on_retry=self.retry_note)

    def retry_note(self, number):
        """Name a repeated attempt. The planning call runs before the ledger exists, so it only updates the progress line."""
        activity = f"{self.last_activity or 'Modellaufruf'} · Anlauf {number} nach Abweisung"
        if self.state is None:
            self.progress(activity)
        else:
            self.save(activity)

    def load_attempts(self):
        self.attempts = restore_attempts(self.folder, self.index)
        self.inherited = len(inherited_attempts(self.folder))

    def sources_used(self):
        """The source candidates this run attempted itself, which its source limit counts."""
        if self.attempts is None:
            self.load_attempts()
        return len(self.attempts) - self.inherited

    def set_index(self, index):
        signature = digest(index.model_dump())
        if self.reader is not None and signature == self.state.get("index_hash"):
            return  # the same sources and failures: the reader stands, and counting a large corpus takes seconds
        self.index = index
        save_index(self.root, self.work.name, self.folder / "indexes" / f"{signature}.json", index)
        self.state["index_hash"] = signature
        self.reader = SourceReader(index, self.reader)

    def adopt_provided_works(self):
        """Works the editor provided since the last pass (provided_works): read into this run's index as the
        published works they are, and each blocked question they were provided for takes them up in a new attempt.
        A work that cannot be read is recorded with its reason and not tried again. Returns the reopened tasks.

        A work is read once and taken up once per question: ``tasks`` of its record names the questions it reached.
        Before (review 2026-12-23), a work was adopted once at all, so the same file provided for a second blocked
        question later never reopened that one."""
        rows = provided_works.inventory(self.root)
        with self.guarded():
            adopted = {key: dict(value) for key, value in self.state.get("provided_works", {}).items()}
            sources, reopened = list(self.index.sources), []

            def waiting(task_id):
                task = self.state["tasks"].get(task_id)
                return (task and task["status"] == "blocked" and not task.get("accepted_gap")
                        and task.get("outcome") != "prerequisite_block")
            for row in rows:
                record = adopted.get(row["id"])
                if record is None:
                    try:
                        document, _ = import_source(provided_works.candidate(row), self.root, self.work.name,
                                                    local=provided_works.work_path(self.root, row), citation=row["citation"])
                    except (AppError, OSError, ValueError) as exc:
                        adopted[row["id"]] = {"error": str(exc), "at": now()}
                        continue
                    record = adopted[row["id"]] = {"source_id": document.id, "at": now(), "tasks": []}
                    known = next((n for n, source in enumerate(sources) if source.id == document.id), None)
                    if known is None:
                        sources.append(document)
                    elif sources[known].text_hash == document.text_hash and sources[known].citation != document.citation:
                        # The same file with a corrected citation: the passages and their ids stay.
                        sources[known] = document
                if "source_id" not in record:
                    continue
                if "tasks" not in record:
                    # Adopted before the questions were recorded. Only a blocked question no provided work ever gave an
                    # attempt was passed over; every other has had its attempt or got by without one.
                    record["tasks"] = [t for t in row.get("tasks", [])
                                       if not (waiting(t) and not self.state["tasks"][t].get("provided_work"))]
                joined = [t for t in row.get("tasks", []) if t not in record["tasks"]]
                for task_id in joined:
                    if waiting(task_id):
                        self.reopen_task(self.state["tasks"][task_id], activity="Bereitgestelltes Werk wird gelesen",
                                         provided_work=row["id"],
                                         feedback=[f"The editor provided a copy of {row['citation']} as source "
                                                   f"{record['source_id']}. Read it first: it is the published work "
                                                   "itself, not a note."])
                        reopened.append(task_id)
                record["tasks"] = sorted({*record["tasks"], *joined})
            if adopted == self.state.get("provided_works", {}):
                return []
            self.state["provided_works"] = adopted
            self.set_index(self.index.model_copy(update={"sources": sources}))
            if reopened:
                self.release_dependents()
            self.save("Bereitgestellte Werke werden eingelesen")
            return reopened

    def accepted_tasks(self):
        return {tid: row["accepted_gap"] for tid, row in self.state["tasks"].items() if row.get("accepted_gap")}

    def accepted_summary(self):
        """Accepted gaps with their fixed obligations, for the quality report and the closing prompts."""
        tasks = {t.id: t for t in QuestionPlan.model_validate(self.state["plan"]).tasks}
        return {tid: {"question": tasks[tid].question, "question_ids": list(tasks[tid].question_ids),
                      "requirement_ids": list(tasks[tid].requirement_ids), "reason": gap.get("reason", "")}
                for tid, gap in self.accepted_tasks().items() if tid in tasks}

    def reopen_unsearched(self):
        """Tasks an earlier recovery rule blocked without ever searching the web get that search now.

        Until 2026-09-20 the single automatic strategy change was spent on unread saved passages, so
        a task ended as ``evidence_block`` or ``search_block`` with no web attempt while the run had
        search rounds left. Such a task is not a concrete gap yet: it resumes at its saved step with
        the web search as its next recovery. Accepted gaps, budget blocks and tasks blocked by the
        new rule (a web attempt made or none left) stay as they are; prerequisite blocks that only
        waited for such a task are decided again once it finishes.
        """
        with self.guarded():
            reopened = []
            for task_id, row in self.state["tasks"].items():
                if reopenable(row, self.state.get("limits")):
                    row.update(status="researching", pending=None, fallbacks=1, no_progress=2, outcome=None,
                               activity="Websuche für diese Frage wird nachgeholt")
                    reopened.append(task_id)
            if reopened:
                for row in self.state["tasks"].values():
                    if row["status"] == "blocked" and row.get("outcome") == "prerequisite_block" and not row.get("accepted_gap"):
                        row.update(status="pending", outcome=None, reason="", activity="Noch nicht bearbeitet")
                self.save("Blockierte Teilfragen ohne Websuche werden mit einer Websuche fortgesetzt")
            return reopened

    def adopt_accepted_gaps(self):
        with self.guarded():
            changed = False
            for task_id, approval in self.accepted().items():
                row = self.state["tasks"].get(task_id)
                if row is not None and row["status"] == "blocked" and not row.get("accepted_gap"):
                    row.update(accepted_gap=approval, outcome="accepted_gap",
                               activity="Lücke ausdrücklich akzeptiert; das Dossier wird ohne diese Teilfrage abgeschlossen")
                    changed = True
            if changed:
                self.save("Akzeptierte Lücken werden übernommen")

    def adopt_retries(self):
        """A new attempt the user asked for: the blocked task returns to research with a fresh recovery
        ladder, the allowance of a new question on top of what it used, and the hint as feedback.

        Each request is adopted once. A task that blocks again waits for a new explicit request, so a
        resume never repeats a failed attempt on its own. Tasks that only waited for such a task are
        decided again once it finishes, as after the automatic web search.
        """
        with self.guarded():
            reopened = []
            for task_id, request in self.retries().items():
                row = self.state["tasks"].get(task_id)
                if (row is None or row["status"] != "blocked" or row.get("accepted_gap")
                        or row.get("retry_adopted") == request["requested_at"]):
                    continue
                hint = (request.get("hint") or "").strip()
                self.reopen_task(row, activity="Neuer Versuch auf ausdrücklichen Wunsch",
                                 feedback=[*(["Note from the editor: " + hint] if hint else []),
                                           "The editor asked for a new attempt after this question was blocked. Change the "
                                           "strategy: other search terms, other sources or other passages. Do not repeat the "
                                           "steps that already failed."],
                                 retry_adopted=request["requested_at"], retries=row.get("retries", 0) + 1)
                reopened.append(task_id)
            if reopened:
                self.release_dependents()
                self.save("Blockierte Teilfragen werden auf ausdrücklichen Wunsch erneut versucht")
            return reopened

    def adopt_access_gaps(self):
        """Criteria the user accepted as access gaps: the blocked task returns with them narrowed to what
        the readable sources can show. The answer and the next review see the refused source and its
        evidence (``access_gaps`` on the row); every other criterion is judged as before."""
        with self.guarded():
            reopened = []
            approvals = self.access_gaps()
            for task_id, row in self.state["tasks"].items():
                known = row.get("access_gaps", [])
                new = [gap for gap in approvals if gap["task_id"] == task_id and gap not in known]
                if not new or row["status"] != "blocked" or row.get("accepted_gap"):
                    continue
                names = ", ".join(f"criterion {gap['criterion']}" for gap in new)
                self.reopen_task(row, activity="Zugangslücke akzeptiert; die Antwort wird ohne den gesperrten Teil geprüft",
                                 feedback=[f"The editor accepted an access gap for {names}. " + ACCESS_GAP_READER],
                                 access_gaps=[*known, *new],
                                 resubmit=digest(row["draft_answer"]) if row.get("draft_answer") else None)
                reopened.append(task_id)
            if reopened:
                self.release_dependents()
                self.save("Akzeptierte Zugangslücken werden übernommen")
            return reopened

    def reopen_task(self, row, *, activity, feedback, **fields):
        """A blocked task returns to research with a fresh recovery ladder and the allowance of a new
        question on top of what it used. The caller holds the ledger lock.

        ``step`` counts on (its folders are numbered by it), so the steps a new question may take come on top of the
        ones used. Before (review 2026-12-23), every attempt also kept what the attempts before it had left over."""
        limits = self.state["limits"]
        row.update(status="researching", pending=None, outcome=None, reason="", no_progress=0, fallbacks=0,
                   answer_locked=False, auto_stop=None, revise_only=False,
                   extra_steps=row["step"],
                   extra_web_attempts=row.get("extra_web_attempts", 0) + limits["web_attempts"],
                   pass_web_start=row.get("web_attempts", 0),
                   activity=activity, feedback=feedback, **fields)

    def release_ready(self):
        """A question blocked only because a prerequisite had no verified answer yet is taken up again once
        every prerequisite is verified; a prerequisite accepted as a gap keeps it blocked, except a synthesis,
        which goes on without it (gap_prerequisites). Before, only an explicit new attempt took it up (Asimov,
        2026-09-27: t15 kept waiting for a t14 that had passed)."""
        with self.guarded():
            tasks = {task.id: task for task in QuestionPlan.model_validate(self.state["plan"]).tasks}
            released = []
            for task_id, row in self.state["tasks"].items():
                if row["status"] != "blocked" or row.get("outcome") != "prerequisite_block" or row.get("accepted_gap"):
                    continue
                if all(prerequisite_met(tasks[task_id], dep, self.state) for dep in tasks[task_id].depends_on):
                    row.update(status="pending", outcome=None, reason="", activity="Voraussetzungen geprüft; wird bearbeitet")
                    released.append(task_id)
            if released:
                self.save("Teilfragen, deren Voraussetzungen inzwischen geprüft sind, werden bearbeitet")
            return released

    def settle_residual(self):
        """Finishing with residual objections (``self.residual``): a question reopened in the last rework but
        now blocked only by prerequisites whose reworks are spent gets no further rework either. It returns
        to the answer and verification it had before that reopening (Asimov, 2026-09-27: t15 waited for t14)."""
        with self.guarded():
            tasks = {spec["id"]: spec for spec in self.state["plan"]["tasks"]}
            spent = {tid for tid, row in self.state["tasks"].items()
                     if row["status"] == "blocked" and row.get("outcome") == "audit_block"}
            restored = []
            for task_id, row in self.state["tasks"].items():
                if row["status"] != "blocked" or row.get("outcome") != "prerequisite_block" or row.get("accepted_gap"):
                    continue
                previous = (row.get("reopenings") or [{}])[-1]
                unmet = [dep for dep in tasks[task_id].get("depends_on", [])
                         if self.state["tasks"][dep]["status"] != "verified"]
                if not previous.get("previous_answer") or not previous.get("previous_verification") or not unmet \
                        or not set(unmet) <= spent:
                    continue
                row.update(status="verified", answer=previous["previous_answer"],
                           verification=previous["previous_verification"],
                           outcome=previous["previous_answer"].get("outcome", "supported_answer"), reason="",
                           activity="Keine weitere Nachbesserung (Abschluss mit Resteinwänden); zuletzt geprüfte Antwort bleibt")
                restored.append(task_id)
            if restored:
                self.save("Abschluss mit Resteinwänden: zuletzt geprüfte Antworten werden übernommen")
            return restored

    def release_dependents(self):
        """Tasks that only waited for a reopened task are decided again once it finishes."""
        for row in self.state["tasks"].values():
            if row["status"] == "blocked" and row.get("outcome") == "prerequisite_block" and not row.get("accepted_gap"):
                row.update(status="pending", outcome=None, reason="", activity="Noch nicht bearbeitet")

    def open_tasks(self):
        """Tasks in plan order that hold neither a verified answer nor a block: they still need research."""
        return self.plan_order([task_id for task_id, row in self.state["tasks"].items()
                                if row["status"] not in {"verified", "blocked"}])

    def require_answers(self):
        """No dossier and no completion while a question is still open. Every row is verified, blocked (and then
        stopped for or settled by the editor's decision) or an accepted gap; a run never completes silently with
        unanswered questions (Transformer, 2026-10-02: published as completed with two rows still researching)."""
        unanswered = self.open_tasks()
        if not unanswered:
            return
        self.state["phase"] = "questions"
        self.save("Teilfragen ohne geprüfte Antwort; die Recherche wird nicht abgeschlossen")
        raise AppError("Teilfragen ohne geprüfte Antwort: " + ", ".join(unanswered) + ". Die Recherche wird nicht "
                       "abgeschlossen; Antworten und Stand bleiben gespeichert, ein Fortsetzen bearbeitet sie weiter.",
                       code="research_questions_open", status="blocked")

    def budget_counts(self):
        """The run's reserved model calls and search rounds (``budget.json``). Another worker's reservation may be
        rewriting the file at this instant, so it is read through storage.read_text (AGENTS.md)."""
        path = self.work / "budget.json"
        return json.loads(read_text(path)) if path.exists() else {}

    def calls_left(self):
        return self.budget_counts().get("model_calls", 0) < self.limits().model_calls

    def advice_affordable(self, pending=0):
        """Room for one advisor call and one new attempt on top of what the verified questions still need,
        and on top of ``pending`` advice already under way, each of which may reopen its question too.
        Search rounds are not part of it: an advice without a round left goes on without a search of its own."""
        projection = budget_projection(self.work, self.state, self.limits(), root=self.root)
        return (projection["remaining"] - projection["minimum_remaining_calls"]
                >= (1 + pending) * (1 + projection["expected_calls_per_task"]))

    def advise(self):
        """Before the run stops for blocked questions: one advisor call per new block, and one automatic
        new attempt per question where the advisor recommends it. Returns whether a task was reopened.

        A question that only waits for its prerequisite gets no advice of its own, and neither does one whose
        reworks are spent (``audit_block``): the audit's objections are its diagnosis, and an automatic attempt
        would step round the rework limit (Asimov, 2026-09-27: t02 and t04 were reopened a third time). Without
        room in the call budget the advice is skipped, so the stop and its decisions come as before.

        With several workers, up to that many questions are advised at once, as their answers are researched
        (2026-09-30: 18 blocked Asimov questions would have waited about an hour for one advisor call after
        another)."""
        if not self.advisor:
            return False
        specs = {task.id: task for task in QuestionPlan.model_validate(self.state["plan"]).tasks}
        with self.guarded():
            blocked = [task_id for task_id, row in self.state["tasks"].items()
                       if row["status"] == "blocked" and not row.get("accepted_gap")
                       and row.get("outcome") not in {"prerequisite_block", "audit_block"}
                       and (row.get("advice") or {}).get("key") != block_key(row)]
        reopened = []
        if self.workers == 1:
            for task_id in blocked:
                if not self.advice_affordable():
                    break
                if self.advise_task(specs[task_id]):
                    reopened.append(task_id)
        else:
            reopened = self.advise_concurrently([specs[task_id] for task_id in blocked])
        if reopened:
            with self.guarded():
                self.release_dependents()
                self.save("Blockierte Teilfragen werden nach der Beratung automatisch erneut versucht")
        return bool(reopened)

    def advise_concurrently(self, specs):
        """Advise up to ``workers`` questions at once, each only while the budget has room for it beside the
        advice under way; a failure lets the others finish their call, saves and is raised. Returns the
        reopened task ids."""
        queue, running, reopened = list(specs), {}, []
        with ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="advice") as pool:
            try:
                while True:
                    with self.guarded():
                        while queue and len(running) < self.workers and self.advice_affordable(len(running)):
                            spec = queue.pop(0)
                            running[pool.submit(copy_context().run, self.advise_task, spec)] = spec.id
                        if not running:
                            # Nothing under way and no room for the next one: the rest stops for decisions.
                            break
                    done, _ = wait(running, return_when=FIRST_COMPLETED)
                    for future in done:
                        task_id = running.pop(future)
                        if future.result():
                            reopened.append(task_id)
            except BaseException:
                wait(running)
                self.save()
                raise
        return reopened

    def advice_prompt(self, spec, row, folder, key, *, search=None, replace=False):
        """The advisor's prompt for one block and whether it may search, saved before the call
        (``advice_<key>_request.json``): a resume that finds the call's receipt asks the same question and replays it,
        although the counts in the prompt have moved on since. Without a receipt the prompt is made afresh. The
        caller holds the ledger lock."""
        path = folder / f"advice_{key}_request.json"
        if path.exists() and not replace and (folder / f"advice_{key}.json").exists():
            return read_value(path)
        counts = self.budget_counts()
        rounds = counts.get("search_rounds", 0)
        search = rounds < self.limits().search_rounds if search is None else search
        limits = {"sources": {"used": self.sources_used(), "limit": self.limits().sources},
                  "search_rounds": {"used": rounds, "limit": self.limits().search_rounds},
                  "model_calls": {"used": counts.get("model_calls", 0), "limit": self.limits().model_calls}}
        # The index holds the failure of every search; receipts written before 2026-12-23 repeat them all.
        failures = list(self.index.failures)
        failures += [f for receipt in row.get("search_receipts", []) for f in receipt.get("retrieval_failures", [])
                     if f not in failures]
        prompt = (TERMINOLOGY + instructions("block_advice") + "\n" +
                  json.dumps(advice_request(spec, row, self.index.sources, failures, limits, web_search=search),
                             ensure_ascii=False, default=str))
        request = {"prompt": prompt, "search": search, **({"search_fallback": True} if replace else {})}
        save_value(path, request)
        return request

    def consult(self, folder, key, request):
        return cached_call(folder, f"advice_{key}", BlockAdvice, request["prompt"],
            lambda p, s: self.generate(folder, f"advice_{key}", p, s, f"{self.call_version}.{ADVICE_VERSION}",
                                       search=request["search"], advisor=True), on_retry=self.retry_note)

    def advise_task(self, spec):
        """One advisor call for one blocked question and, where it recommends it, the automatic new attempt.
        Returns whether the question was reopened; only its own row changes.

        The advisor reads every earlier advice on the question with what became of it (advice_history); the
        history is kept on the row beside the latest advice."""
        with self.guarded():
            row = self.state["tasks"][spec.id]
            key = block_key(row)
            self.progress(f"Blockierte Frage wird beraten: {spec.question}")
            folder = self.task_folder(spec, row) / "advice"
            history = advice_history(row)
            request = self.advice_prompt(spec, row, folder, key)
        try:
            advice = self.consult(folder, key, request)
        except AppError as exc:
            # Advice beside this one took the last search round between this call's decision and its reservation
            # (research.reserve_call). It goes on without a search of its own instead of stopping the whole run for
            # an approval (Asimov, 2026-10-01: the last run ended at 91 of 94 rounds that way).
            if not request["search"] or exc.code != "research_budget_exhausted" or not self.calls_left():
                raise
            with self.guarded():
                request = self.advice_prompt(spec, row, folder, key, search=False, replace=True)
            advice = self.consult(folder, key, request)
        with self.guarded():
            if history:
                row["advice_history"] = history
            row["advice"] = {**advice.model_dump(), "key": key, "at": now(), "web_search": request["search"],
                             "sections_read": len(row.get("read_refs", [])),
                             **({"search_fallback": True} if request.get("search_fallback") else {})}
            allowed, stopped = automatic_retry(row)
            reopened = advice.recommendation == "retry" and allowed
            if reopened:
                self.reopen_task(row, activity="Neuer Versuch nach Beratung", feedback=retry_feedback(advice),
                                 auto_retries=row.get("auto_retries", 0) + 1,
                                 auto_retry_read=len(row.get("read_refs", [])))
            elif advice.recommendation == "retry":
                row["auto_stop"] = stopped
            self.save(f"Beratung zur blockierten Frage gespeichert: {spec.question}"
                      + (" (ohne eigene Websuche: die letzte Suchrunde ging an eine gleichzeitig beratene Frage)"
                         if request.get("search_fallback") else ""))
        return reopened

    def save(self, activity=None, *, budget_request=None):
        # Whole-ledger writes: state, probes, the public ledger and its markdown, then the progress line.
        with self.guarded():
            if activity and "Anlauf" not in activity:
                self.last_activity = activity
            self._save(activity, budget_request)

    def _save(self, activity, budget_request):
        self.state["budget_projection"] = budget_projection(self.work, self.state, self.limits(), budget_request,
                                                            root=self.root)
        if self.attempts is not None:
            self.state["source_attempt_count"] = self.sources_used()
        save_value(self.folder / "state.json", self.state)
        write_json(self.folder / "gap_probes.json", self.state.get("gap_probes", []))
        public = public_ledger(self.state, self.index)
        write_json(self.work / "research_questions.json", public)
        atomic_text(self.work / "research_questions.md",
                    render_question_ledger(public, self.state["budget_projection"], self.state["phase"],
                                           self.reader.lookup, language=self.config.language))
        if activity:
            self.progress(activity)

    def stored_answer_errors(self, task, row):
        """Why a stored verified answer, intact as saved, no longer passes today's checks: its fixed answer checks,
        its stored review's verdict and, under the current evidence version, the support receipts. Empty while it
        passes."""
        try:
            answer = QuestionAnswer.model_validate(row["answer"])
            review = AnswerReview.model_validate(row["verification"]["review"])
            errors = answer_errors(answer, task, self.reader, set(row["read_refs"]))
            if not review_passes(review, task):
                errors.append("The stored review of this answer no longer passes the review rules.")
            if self.state.get("evidence_version") == EVIDENCE_VERSION:
                refs = [e.reference for f in answer.findings for e in f.evidence]
                errors.extend(support_errors(answer.findings, review, read_context(self.reader, refs)))
        except (AppError, ValueError) as exc:
            # A receipt shape a tightened contract refuses is a recheck as well, not a stop.
            errors = [str(exc)]
        return errors

    def revalidate_answers(self, stale, rechecks=None):
        """Send back verified answers whose prerequisites changed (``stale``) or that today's checks no longer pass
        (``rechecks``: task id to its errors). What builds on one of them follows when that one ends with another
        answer (recheck_dependents), level by level through a chain."""
        rows = self.state["tasks"]
        specs = {task["id"]: task for task in self.state["plan"]["tasks"]}
        rechecks = rechecks or {}
        for task_id in stale:
            # Scoped by the passages of the prerequisites whose answers changed since its verification.
            verification = rows[task_id].get("verification")
            changed = changed_prerequisites(specs[task_id].get("depends_on", []), self.state, verification)
            joined = [tid for tid in changed if tid not in (verification or {}).get("prerequisite_hashes", {})]
            revalidate(rows[task_id], scope_refs=prerequisite_refs(self.state, changed),
                       feedback=[JOINED_FEEDBACK + ", ".join(joined) + "."] if joined else None)
        for task_id, errors in rechecks.items():
            revalidate(rows[task_id], activity="Geprüfte Antwort wird nach geänderten Prüfregeln erneut geprüft",
                       feedback=["This answer was verified under earlier checks and is reviewed again under today's. Keep "
                                 "what still holds; correct exactly these points where they concern the answer: "
                                 + " ".join(dict.fromkeys(errors))])
        changed = self.plan_order([*stale, *rechecks])
        if not changed:
            return
        self.state["dirty_tasks"] = self.plan_order([*self.state.get("dirty_tasks", []), *changed])
        if self.state["phase"] in {"synthesis", "audit", "completed"}:
            # This audit round's receipts answered the old answers: the dossier is made again in a round of its own,
            # as after an audit's reopening.
            self.state.update(phase="questions", audit_round=self.state["audit_round"] + 1)

    def recheck_dependents(self):
        """The verified answers whose prerequisites ended with another answer go back to be checked against it
        (question_dependencies.outdated_dependents). Asked after every pass, so no dossier rests on an answer
        checked against an old one. Returns their ids."""
        with self.guarded():
            tasks = QuestionPlan.model_validate(self.state["plan"]).tasks
            stale = outdated_dependents(tasks, self.state)
            if stale:
                self.revalidate_answers(stale)
                self.save("Antworten, deren Voraussetzung sich geändert hat, werden gegen sie nachgeprüft")
            return stale

    def initialise(self, discovery, index, dossier, context):
        binding = digest({"brief": quality_brief(self.config), "questions": [q.model_dump() for q in discovery.questions],
                          "initial_sources": [(s.id, s.raw_hash, s.text_hash) for s in index.sources]})
        path = self.folder / "state.json"
        if self.extends and not path.exists():
            self.begin_extension(discovery, index, binding)
        if path.exists():
            self.state = read_value(path)
            if self.state["version"] != VERSION or self.state["input_hash"] != binding:
                raise AppError("Rechercheplan passt nicht zum ursprünglichen Auftrag.", code="inputs_changed", status="blocked")
            self.index = load_index(self.root, self.folder / "indexes" / f"{self.state['index_hash']}.json")
            if digest(self.index.model_dump()) != self.state["index_hash"]:
                raise AppError("Quellenindex passt nicht zum Recherchestand.", code="invalid_source_snapshot", status="blocked")
            check_sources(self.root, self.index)
            self.reader = SourceReader(self.index)
            self.load_attempts()
            unstarted = all(row["status"] not in {"verified", "blocked"} for row in self.state["tasks"].values())
            rechecks = {}
            tasks = QuestionPlan.model_validate(self.state["plan"]).tasks
            for task in tasks:
                row = self.state["tasks"][task.id]
                if row["status"] != "verified":
                    continue
                verification = row.get("verification", {})
                if (verification.get("answer_hash") != digest(row["answer"]) or
                    any(self.reader.sources[sid].text_hash != value for sid, value in verification["source_hashes"].items())):
                    raise AppError("Gespeicherte Antwortprüfung ist nicht konsistent.",
                                   code="invalid_research_checkpoint", status="blocked")
                errors = self.stored_answer_errors(task, row)
                if errors:
                    # The answer and its review are intact, but today's rules no longer pass them: a rule tightened
                    # since. The answer is checked again under them, as a changed prerequisite sends it back below.
                    # Before (2026-10-02), every later tightening stopped each run on its next resume for good.
                    rechecks[task.id] = errors
            # A prerequisite was reworked after an answer was verified: the answer is checked against it again, as
            # after every pass. Before, the resume stopped for good (Ontologies, 2026-10-02: t53, noted after its
            # reworks, kept an answer checked against t52's old answer).
            stale = [tid for tid in outdated_dependents(tasks, self.state) if tid not in rechecks] \
                if self.state.get("evidence_version") == EVIDENCE_VERSION else []
            self.revalidate_answers(stale, rechecks)
            if self.state["phase"] == "completed" and self.open_tasks():
                # Completed with questions still open (Transformer, 2026-10-02: two rows still researching): they are
                # answered first, and the dossier is made again in an audit round of its own.
                self.state.update(phase="questions", audit_round=self.state["audit_round"] + 1)
            # No task is running when a resume starts, whatever the interrupted worker had in flight;
            # ledgers of an earlier version named that one task in ``active_task``.
            self.state["active_tasks"] = []
            self.state.pop("active_task", None)
            if (self.plan_gate is not None and self.state["phase"] == "questions"
                    and not self.state.get("plan_approval") and unstarted):
                # A plan made before the gate existed, with no task finished yet: nothing is lost by
                # projecting it now and letting the operator approve it or cap it before the first call.
                self.state["phase"] = "awaiting_plan_approval"
            if self.state.get("evidence_version") != EVIDENCE_VERSION:
                # Preserve the old receipt verbatim, but never relabel it as clause-level verification.
                save_value(self.folder / "legacy_evidence_state.json", self.state)
                for row in self.state["tasks"].values():
                    if row.get("answer"):
                        row["legacy_verification"] = row.get("verification")
                        row.update(draft_answer=row["answer"], answer=None, status="researching", step=0, extra_steps=0,
                                   pending=None, no_progress=0, fallbacks=0,
                                   feedback=["Retain this answer and add explicit claim contracts for the stronger evidence review."])
                    row["dependency_revision"] = row.get("dependency_revision", 0) + 1
                self.state.update(evidence_version=EVIDENCE_VERSION, phase="questions",
                                  audit_round=self.state["audit_round"] + 1,
                                  dirty_tasks=[t["id"] for t in self.state["plan"]["tasks"]])
            self.adopt_dossier_rebuild()
            self.timings = self.state.setdefault("call_timings", [])
            self.save("Gespeicherte Antworten und offene Recherchefragen werden übernommen")
            return
        discovery, index, dossier, context, migration = bootstrap_legacy(
            self.root, self.work, discovery, index, dossier, context)
        gaps = _gaps(dossier, migration)
        self.progress("Leitfragen werden in überprüfbare Rechercheaufgaben aufgeteilt")
        # Calls before the ledger existed (discovery, an earlier planning attempt) count for the projection too.
        self.timings = run_timings(self.work)
        planning_path = self.folder / "planning_budget.json"
        planning_budget = None
        if planning_path.exists() or not (self.folder / "plan.json").exists():
            planning_budget = self.planning_allowance(planning_path)
        suffix = ""
        if (self.folder / "plan.json").exists() and any("depends_on" not in task for task in read_value(self.folder / "plan.json")["tasks"]):
            # A pre-ledger planning receipt has no binding for the new schema. Retain it and
            # make a separately budgeted plan; do not overwrite or mislabel the old receipt.
            suffix = "_evidence_v1"
        generation = self.plan_generation()
        plan, groups, note = self.plan_tasks(discovery, dossier, gaps, planning_budget, suffix, generation=generation)
        tasks = {t.id: pending_task() for t in plan.tasks}
        self.state = {"version": VERSION, "input_hash": binding, "plan": plan.model_dump(), "tasks": tasks,
                      **({"scope_unresolved": note} if note else {}),
                      "evidence_version": EVIDENCE_VERSION, "prompt_generation": generation,
                      "discovery": discovery.model_dump(), "seed_dossier": dossier.model_dump() if dossier else None,
                      "migration": migration, "gaps": gaps, "phase": "questions", "audit_round": 0,
                      "task_groups": groups,
                      "dirty_tasks": [t.id for t in plan.tasks], "active_tasks": [],
                      "limits": {"steps_per_question": MAX_STEPS, "web_attempts": MAX_WEB_ATTEMPTS,
                                 "reopenings": MAX_REOPENINGS},
                      "call_timings": self.timings, "plan_caps": [], "plan_revisions": [],
                      # The brief's focus questions bound this plan (D-183), so the approval may ask for more.
                      **({"content_cap": planning_budget["content_cap"]}
                         if planning_budget and planning_budget.get("content_cap") else {})}
        self.set_index(index)
        self.load_attempts()
        # Model-free: a lexical pass that asks whether each declared gap already has
        # candidate sections in the corpus. It costs nothing and blocks nothing yet.
        self.state["gap_probes"] = probe(index, gaps, gap_terms=coverage_terms(dossier) if dossier else {})
        self.project_plan()
        if self.plan_gate is None:
            self.save("Rechercheplan gespeichert – einzelne Fragen werden untersucht")
            return
        # No task call before the projected cost was seen and approved (plan_approval.json).
        self.state["phase"] = "awaiting_plan_approval"
        self.save("Rechercheplan gespeichert – wartet auf Freigabe")

    def plan_generation(self):
        """The prompt generation this run plans with, fixed before its first planning call (plan_generation.json). The
        ledger saves it only after planning, so a run stopped during planning resumes with the generation its saved
        plan receipt was made with: a plan made before this file existed is of the generation before the story rules."""
        path = self.folder / "plan_generation.json"
        saved = read_optional_json(path)
        if isinstance(saved, dict) and isinstance(saved.get("prompt_generation"), int):
            return saved["prompt_generation"]
        generation = PROMPT_GENERATION if not (self.folder / "plan.json").exists() else min(
            PROMPT_GENERATION, STORY_GENERATION - 1)
        write_json(path, {"prompt_generation": generation})
        return generation

    def planning_allowance(self, path, *, cap=None):
        """The allowance the planner sees, saved once so replays judge a plan by the same rule. A trial project plans
        at most its own few sub-questions (trial.plan_cap, D-157). Without a requested cap, the brief's focus questions
        bound the plan (question_budget.content_tasks, D-183) where they allow fewer sub-questions than the calls."""
        if path.exists():
            return read_value(path)
        cap = plan_cap(self.config, cap)
        used = self.budget_counts().get("model_calls", 0)
        limit = self.limits().model_calls
        per_task, source = expected_calls_per_task(self.work, self.root, self.state)
        affordable = affordable_tasks(used, limit, per_task)
        content = content_tasks(self.config, len(self.extends["requirement_ids"]) if self.extends else None) \
            if cap is None else None
        allowance = {"used": used, "approved_limit": limit, "minimum_calls_per_task": 2,
                     "expected_calls_per_task": per_task, "expected_calls_source": source,
                     "max_tasks": min(cap or content or affordable, affordable),
                     "synthesis": "One call for a fresh dossier, or one patch per four tasks for an inherited dossier, plus two final audits."}
        if cap:
            allowance["requested_max_tasks"] = cap
        elif content < affordable:
            allowance["content_cap"] = content
        save_value(path, allowance)
        return allowance

    def project_plan(self):
        """What the current plan is expected to cost; written beside the ledger for Studio, CLI and the gate."""
        projection = plan_projection(self.work, self.root, self.state, self.limits())
        write_json(self.folder / "plan_projection.json", projection)
        return projection

    def review_plan(self):
        """Stop before the first task call until the projected plan is approved.

        An approval with a cap below the task count plans again under that cap, once per cap, and
        presents the new plan; the operator always approves the plan that will actually run. A plan the brief's focus
        questions bounded (``content_cap``, D-183) is planned again under a higher cap the same way.
        """
        if self.state["phase"] != "awaiting_plan_approval":
            return
        if self.plan_gate is None:
            self.state["phase"] = "questions"
            self.save("Rechercheplan übernommen – einzelne Fragen werden untersucht")
            return
        while True:
            projection = self.project_plan()
            approval = self.plan_gate(projection)
            cap = (approval or {}).get("max_tasks")
            recut = cap is not None and (cap < projection["tasks"] or
                                         (projection.get("content_cap") and cap > projection["content_cap"]))
            if approval is None or (recut and cap in self.state.get("plan_caps", [])):
                self.save("Der Rechercheplan wartet auf Freigabe")
                raise AppError(plan_review_message(projection, self.work.name), code="research_plan_review", status="blocked")
            if recut:
                self.replan(cap)
                continue
            self.state.update(phase="questions", plan_approval=approval)
            self.save("Rechercheplan freigegeben – einzelne Fragen werden untersucht")
            return

    def replan(self, cap):
        """Plan again under an approved cap; the previous plan's receipts stay, the new one waits for approval."""
        discovery = ResearchDiscovery.model_validate(self.state["discovery"])
        dossier = ResearchDossier.model_validate(self.state["seed_dossier"]) if self.state.get("seed_dossier") else None
        gaps = self.state["gaps"]
        previous = digest(self.state["plan"])
        self.progress(f"Der Rechercheplan wird auf höchstens {cap} Teilfragen neu zugeschnitten")
        suffix = f"_cap{cap}"
        planning_budget = self.planning_allowance(self.folder / f"planning_budget{suffix}.json", cap=cap)
        if self.extends:
            # Only the added sub-questions are cut again; the answered ones and their answers stay.
            plan, groups, note = self.plan_tasks(self.added_discovery(discovery), None, {}, planning_budget, suffix,
                                                 generation=self.prompt_generation)
            self.join_plan(plan, groups)
        else:
            plan, groups, note = self.plan_tasks(discovery, dossier, gaps, planning_budget, suffix,
                                                 generation=self.prompt_generation)
            self.state.update(plan=plan.model_dump(), tasks={t.id: pending_task() for t in plan.tasks}, task_groups=groups,
                              dirty_tasks=[t.id for t in plan.tasks], active_tasks=[])
            self.state["gap_probes"] = probe(self.index, gaps, gap_terms=coverage_terms(dossier) if dossier else {})
        self.state.pop("scope_unresolved", None)
        if note:
            self.state["scope_unresolved"] = note
        self.state.update(plan_caps=[*self.state.get("plan_caps", []), cap],
                          plan_revisions=[*self.state.get("plan_revisions", []),
                                          {"cap": cap, "previous_plan_hash": previous,
                                           "plan_hash": digest(self.state["plan"]), "tasks": len(plan.tasks)}])
        self.save(f"Rechercheplan mit {len(plan.tasks)} Teilfragen gespeichert – wartet auf Freigabe")

    def plan_tasks(self, discovery, dossier, gaps, planning_budget, suffix="", *, generation):
        """One planning call, then the scope review in at most two passes; returns the plan, its split groups and the
        note of a second pass that still split a larger share (None when the review converged). ``generation`` is the
        run's prompt generation: from STORY_GENERATION on the plan also asks for the story a listener follows."""
        story = generation >= STORY_GENERATION
        # A plan that only adds to an answered one covers the added requirements and knows the questions already there.
        answered = [{"id": spec["id"], "question": spec["question"]} for spec in self.earlier_tasks()]
        taken = [row["id"] for row in answered]
        added = self.extends["requirement_ids"] if self.extends else None

        def validated(candidate):
            validate_plan(candidate, self.config, discovery, dossier, gaps, added=added, taken=taken)
        prompt = (TERMINOLOGY + TEACHING_SCOPE +
            instructions("question_plan", language=self.config.language) +
            (" " + instructions("story_plan") if story else "") +
            (" " + instructions("question_plan_extension") if answered else "") + "\n" + json.dumps({
                "brief": self.plan_brief(), **research_day(self.config, self.work),
                **({"answered_questions": answered} if answered else {}),
                "questions": [q.model_dump() for q in discovery.questions],
                "gaps": gaps, "existing_findings": [f.model_dump() for f in dossier.findings] if dossier else []}, ensure_ascii=False))
        if planning_budget is not None:
            head, data = prompt.rsplit("\n", 1)
            prompt = (head + " " + instructions("question_plan_allowance") + "\n" +
                json.dumps({**json.loads(data), "planning_budget": planning_budget}, ensure_ascii=False))
        # The cap is a stable snapshot from planning time, so replays judge a plan by the same rule.
        max_tasks = (planning_budget or {}).get("max_tasks")

        def within_cap(candidate, final, limit):
            if not final and limit and len(candidate.tasks) > limit:
                raise AppError(f"Der Plan umfasst {len(candidate.tasks)} Aufgaben; das genehmigte Aufruflimit trägt "
                               f"erfahrungsgemäß höchstens {limit}. Zusammengehörige Verpflichtungen in einer "
                               "Aufgabe bündeln, ohne Anforderungen wegzulassen.",
                               code="plan_exceeds_allowance", status="blocked")

        def spread(candidate, final):
            # Only the planner's own answer is judged, and the last permitted answer passes, so a stubborn plan
            # still reaches the plan gate instead of stopping a paid run; a plan already in the ledger stays as it is.
            held = gatekeepers(candidate.tasks)
            if held and not final:
                raise AppError(
                    "Diese Teilfragen halten direkt oder über andere zu viele Teilfragen auf: "
                    + ", ".join(f"{identifier} ({count} von {len(candidate.tasks)})" for identifier, count in held.items())
                    + ". Blockiert eine davon, bleibt alles dahinter blockiert. Eine Voraussetzung nur setzen, wenn die "
                    "Teilfrage deren geprüfte Antwort inhaltlich braucht; Lese- oder Lehrreihenfolge und Einstiegs- oder "
                    "Überblicksfragen sind keine Voraussetzung.", code="invalid_question_plan", status="blocked")

        def check_plan(candidate, final):
            validated(candidate)
            within_cap(candidate, final, max_tasks)
            spread(candidate, final)

        # Nothing is bound to a plan or a scope review before the ledger holds the plan: a run paused between them (quota)
        # and resumed after an update that changed one of their prompts plans again. Before (review 2026-12-23), every
        # resume stopped with invalid_research_checkpoint and only a new run helped.
        if retire_stale_receipt(self.folder, "plan" + suffix, QuestionPlan, prompt):
            self.progress("Der Rechercheplan wird nach einer Aktualisierung neu angefragt")
        # ".deps": the plan prompt that sets prerequisites only for content (2026-09-30); ".story": the story rule.
        plan = self.call(self.folder, "plan" + suffix, QuestionPlan, prompt, validate=check_plan,
                         tag=".deps" + (".story" if story else "") + (".extend" if answered else ""))
        validated(plan)
        groups, note = {}, None
        # Separate model calls, bounded to two passes; no source-reading budget is
        # spent on a plan whose obligations are still bundled into broad chapters.
        for attempt in range(2):
            self.progress("Recherchefragen werden auf einen klar begrenzten Umfang geprüft")
            payload = {"tasks": plan.model_dump()["tasks"]}
            scope_prompt = SCOPE_INSTRUCTIONS
            if max_tasks:
                payload["task_budget"] = {"max_tasks": max_tasks, "current_tasks": len(plan.tasks)}
                scope_prompt = scope_prompt + " " + instructions("scope_task_budget")
            current = plan

            def check_scope(review, final, current=current):
                candidate, _ = scoped_plan(current, review, taken)
                validated(candidate)
                # A split may not push the plan past the cap; a plan already above it is not the reviewer's to shrink.
                within_cap(candidate, final, max(max_tasks, len(current.tasks)) if max_tasks else None)

            scope_prompt += "\n" + json.dumps(payload, ensure_ascii=False)
            retire_stale_receipt(self.folder, f"scope_{attempt}" + suffix, QuestionScopeReview, scope_prompt)
            review = self.call(self.folder, f"scope_{attempt}" + suffix, QuestionScopeReview, scope_prompt,
                               validate=check_scope)
            candidate, splits = scoped_plan(plan, review, taken)
            validated(candidate)
            # A second pass that still splits a few tasks has nearly converged: its splits are adopted, within the task
            # cap its check already enforced (Ontologies, 2026-09-30: 3 of 56 tasks split again stopped the whole run).
            if attempt == 1 and len(splits) > max(1, len(current.tasks) // 10):
                # One that keeps splitting a larger share converges too (2026-10-02): until then it stopped with
                # question_scope_unresolved, which no fresh attempt moved (no call had spent its corrections) and every
                # resume replayed to the same stop; the Ontologies run run_20260930_195553 was abandoned on it. Its
                # splits are adopted where the plan stays within the task cap, else the plan stands as the first pass
                # left it. The note goes with the plan to the plan gate, where the editor approves it or sets a cap.
                limit = max(max_tasks, len(current.tasks)) if max_tasks else None
                adopted = limit is None or len(candidate.tasks) <= limit
                note = scope_note(splits, current, candidate, adopted, limit)
                if not adopted:
                    break
            plan = candidate
            groups.update(splits)
            if not splits:
                break
        return plan, groups, note

    def task_readiness(self, task, *, wait_for_open=False):
        """Whether a task can start: ``done`` (verified or blocked), ``ready`` (every prerequisite
        verified), ``waiting`` (a prerequisite is still being answered; only asked for when tasks run
        side by side) or ``blocked`` after marking the row, because a prerequisite ended without a
        verified answer, an accepted gap included."""
        row = self.state["tasks"][task.id]
        if row["status"] in {"verified", "blocked"}:
            return "done"
        unmet = [dep for dep in task.depends_on if not prerequisite_met(task, dep, self.state)]
        if not unmet:
            return "ready"
        if wait_for_open and not any(self.state["tasks"][dep]["status"] == "blocked" for dep in unmet):
            return "waiting"
        accepted = [dep for dep in unmet if self.state["tasks"][dep].get("accepted_gap")]
        row.update(status="blocked", outcome="prerequisite_block",
                   reason=("Eine vorausgesetzte Teilfrage wurde als Lücke akzeptiert; diese Teilfrage "
                           "kann ohne sie nicht geprüft werden." if accepted else
                           "A required prerequisite has not passed evidence review."))
        return "blocked"

    def research_tasks(self):
        """Answer every open task of the plan: one at a time in plan order, or with several workers
        up to that many tasks whose prerequisites are verified at once."""
        tasks = ordered_tasks(QuestionPlan.model_validate(self.state["plan"]).tasks)
        self.stopping.clear()
        if self.workers == 1:
            for task in tasks:
                if self.task_readiness(task) == "ready":
                    self.ensure_budget()
                    self.research_task(task)
            self.state["active_tasks"] = []
            return
        self.research_tasks_concurrently(tasks)

    def research_tasks_concurrently(self, tasks):
        """Submit ready tasks in plan order, refill as tasks finish, drain in-flight work on failure."""
        remaining, running = list(tasks), {}

        def perform(task):
            try:
                self.research_task(task)
            except BaseException as exc:
                # The other workers finish their current call and stop at their next step boundary.
                self.stopping.set()
                # The Studio shows this wind-down; without it the run looks normal until the last call ends.
                try:
                    write_json(self.folder / "stopping.json", {"task": task.id, "question": task.question, "at": now(),
                               "code": getattr(exc, "code", type(exc).__name__)})
                except OSError:
                    pass
                raise

        def fill(pool):
            kept = []
            for task in remaining:
                readiness = self.task_readiness(task, wait_for_open=True)
                if readiness in {"done", "blocked"}:
                    continue
                if readiness == "ready" and len(running) < self.workers and not self.stopping.is_set():
                    self.ensure_budget()
                    running[pool.submit(copy_context().run, perform, task)] = task
                    continue
                kept.append(task)
            remaining[:] = kept

        with ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="research") as pool:
            try:
                while True:
                    with self.guarded():
                        fill(pool)
                    if not running:
                        if remaining and not self.stopping.is_set():
                            raise AppError("Research task prerequisites contain a cycle.",
                                           code="invalid_question_plan", status="blocked")
                        break
                    done, _ = wait(running, return_when=FIRST_COMPLETED)
                    for future in done:
                        running.pop(future)
                        future.result()
            except BaseException:
                self.stopping.set()
                wait(running)
                self.save()
                raise
        with self.guarded():
            self.state["active_tasks"] = []

    def run(self, discovery, index, dossier=None, context=()):
        self.initialise(discovery, index, dossier, context)
        self.review_plan()
        # The editor's decisions come before the search a blocked question is still owed: an accepted gap was searched
        # once more, and a requested attempt lost its hint to that search (review 2026-12-23).
        self.adopt_retries()
        self.adopt_accepted_gaps()
        self.adopt_access_gaps()
        self.adopt_provided_works()
        self.reopen_unsearched()
        while True:
            self.adopt_accepted_gaps()
            # The editor's decisions on blocked questions first: an access gap or a provided work reopens its question,
            # which keep_spent_answers would otherwise have set back to an earlier answer, dropping the decision.
            self.adopt_access_gaps()
            self.adopt_provided_works()
            self.keep_spent_answers()
            self.research_tasks()
            self.adopt_accepted_gaps()
            # A rework that ended blocked gets its verified answer back at once, with the objection noted as a limit,
            # instead of stopping the run once and restoring it on resume (keep_spent_answers, 2026-10-02).
            self.keep_spent_answers()
            # What builds on a question that ended with another answer is checked against it now, a kept answer
            # included. Before (review 2026-12-23), a kept answer sent back here stopped the run with
            # research_questions_open and waited for a resume.
            if self.release_ready() or self.recheck_dependents():
                continue
            if self.residual() and self.settle_residual() and self.recheck_dependents():
                continue
            blocked = [r for r in public_ledger(self.state)["questions"] if r["status"] == "blocked" and not r["accepted_gap"]]
            if self.residual():
                # Finishing with residual objections: a question blocked only because its reworks are spent
                # keeps its last verified answer, and its objections stay on record.
                blocked = [r for r in blocked if r["outcome"] != "audit_block"]
            if blocked and self.advise():
                continue
            if blocked:
                self.state["phase"] = "blocked"
                self.save("Einzelne Recherchefragen bleiben konkret unbelegt; geprüfte Antworten sind gespeichert")
                raise AppError("Einzelne Recherchefragen bleiben offen. Die geprüften Antworten und konkreten Blockaden sind "
                               "gespeichert. Jede blockierte Teilfrage kann ausdrücklich als Lücke akzeptiert werden, damit das "
                               "Dossier ohne sie abgeschlossen wird.",
                               code="research_questions_blocked", status="blocked")
            self.require_answers()
            dossier, discovery, context = self.compose()
            dossier, review, report = self.audit(dossier, discovery, context)
            if not report["passed"]:
                finish = self.residual()
                if finish:
                    report = self.tolerate(dossier, review, report, finish=finish)
                else:
                    reopened, newly_blocked = self.reopen(dossier, review, report)
                    # Whatever is open is answered before anything is finished, also where the routing reopened nothing.
                    if reopened or newly_blocked or self.open_tasks():
                        continue
                    # Every objection targets an explicitly accepted gap or was routed as an unsupported demand
                    # (a review disagreement): nothing is left to research.
                    report = self.tolerate(dossier, review, report)
            self.require_answers()
            if self.noted_limits() or self.noted_after_reworks():
                # Objections noted as limits instead of reopening their questions: completeness objections to a treated
                # criterion (criterion_covered) and objections to questions whose reworks are spent (keep_spent_answers).
                report = {**report, **({"noted_limits": self.noted_limits()} if self.noted_limits() else {}),
                          **({"noted_after_reworks": self.noted_after_reworks()} if self.noted_after_reworks() else {})}
                self.write_gate(report)
            self.state.update(phase="completed", active_tasks=[])
            closed_now = {c["objection_id"] for c in report.get("objection_checks", []) if c["verdict"] == "closed"}
            if dossier.assembled:
                # An assembled audit checks no closure (prompt generation 3): what the earlier rounds closed is on
                # record in ``closed_objections`` (question_synthesis.reopen). Before (2026-10-02), a residual finish
                # marked long-closed objections residual, because objection_checks is empty there.
                closed_now |= set(self.state.get("closed_objections", []))
            for identifier, objection in self.state.get("objections", {}).items():
                # A residual finish leaves the objections this audit did not close on record as residual.
                residual = (report.get("passed_with_residual_objections") and identifier not in closed_now
                            and objection.get("status") == "open"
                            and (self.state.get("disputed_objections", {}).get(identifier) or {}).get("decision") != "reviewer")
                objection.update(status="residual" if residual else "closed", closure_audit=self.state["audit_round"],
                                 dossier_hash=digest(dossier.model_dump()))
            self.save("Alle Recherchefragen und die Gesamtprüfung sind abgeschlossen")
            destination = self.work / "complete_research"
            files = {"discovery.json": discovery.model_dump(), "source_index.json": self.index.model_dump(),
                     "source_context.json": context, "dossier.json": dossier.model_dump(), "source_review.json": review.model_dump(),
                     "evidence_report.json": report["evidence"],
                     "search_receipts.json": {t: row.get("search_receipts", []) for t, row in self.state["tasks"].items()},
                     "objections.json": self.state.get("objections", {}),
                     "accepted_gaps.json": {"gaps": report.get("accepted_gaps", []),
                                            "residual_objections": report.get("residual_objections", []),
                                            "objections": self.state.get("accepted_gap_objections", {})}}
            if self.state.get("noted_objections"):
                files["noted_objections.json"] = self.state["noted_objections"]
            for name, value in files.items():
                write_json(destination / name, value)
            return [*(destination / name for name in files), self.work / "research_quality_gate.json", self.work / "research_quality.md",
                    self.work / "research_questions.json", self.work / "research_questions.md",
                    *(inside(self.root, s.raw_path) for s in self.index.sources)]


def run_question_research(root, work, config, discovery, index, invoke, progress, *, dossier=None, context=(),
                          limits=None, accepted=None, retries=None, access_gaps=None, disputes=None, residual=None,
                          plan_gate=None, workers=1, advisor=False):
    return QuestionResearch(root, work, config, invoke, progress, limits=limits, accepted=accepted, retries=retries,
                            access_gaps=access_gaps, disputes=disputes, residual=residual, plan_gate=plan_gate, workers=workers,
                            advisor=advisor).run(discovery, index, dossier, context)
