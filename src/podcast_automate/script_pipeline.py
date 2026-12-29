"""Stage implementations of a script run: outline, story material, the story agent's sessions, reviews, publishing.

``scripting.run_script`` resolves inputs, hashes and approvals, then hands ``ScriptRun.stages()`` to the
shared stage runner. Every stage first checks that the approved call allowance can still finish the
selected episodes, so a run stops before spending money it cannot complete with.
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import cached_property

from .call_activity import CALL_SUBJECT
from .content_text import text as wording
from .editorial import CONTINUITY, EPISODE_FRAMING, LISTENABILITY, TEACHING_SCOPE, episode_series_context, terminology
from .errors import AppError
from .evidence_models import EVIDENCE_VERSION
from .execution import run_episode_stage
from .models import EpisodeScript, host_roles_of
from .cast import cast_note, host_roles
from .narration import (STORY_RESEARCH_SETTLED, missing_stories, scope_errors, story_material, unnamed_refs_kept,
                        with_neighbours)
from .prompts import fragment, instructions
from .research import check_money, refund_call, reserve_call, settle_call, settle_external, unanswered
from .research_evidence import single_group_findings
from .research_gap_probe import coverage_terms, gap_id, hit_sources, probe, settle, statuses, unread
from .research_ledger import read_value
from .research_patches import corrected_call, re_asked
from .research_quality import partly_supported
from .run_budget import effective_limits
from .runner import manifest_path, run_observer
from .script_advisories import dialogue_shape
from .script_artifacts import SPOKEN_WORDS_PER_MINUTE, publish_scripts, script_metrics
from .script_budget import ensure_script_budget
# NOTED_CATEGORIES: review points that stop nothing once repairs are spent; shared with progress and projection.
from .script_checkpoints import NOTED_CATEGORIES, finished, series_adoption
from .script_checks import (RELAXED_REVIEW_VERSIONS, SCRIPT_REVIEW_VERSION, checked_series_plan, episode_limits,
                            episode_sources, planning_dossier, quotation_errors, research_limits,
                            revision_floor, script_review_signature, validate_script)
from .script_evidence import (SCRIPT_EVIDENCE_INSTRUCTIONS, is_claim_drift, settle_receipts, source_corrections,
                              validate_claim_checks)
from .script_models import KnowledgeModel, ScriptReview, SeriesPlan, episode_findings
from .series_review import assess_series, load_series_review, require_passing_series, reviewed_scripts
from .storage import atomic_text, digest, file_hash, file_lock, read_optional_json, read_text, write_json
from .story_agent import earlier_changes, orientation, require_writer, story_entry, used_documents
from .story_agent import write_episode as story_episode
from .teaching import EDITORIAL_REVIEW_VERSION, prerequisite_context
from .teaching_research import apply_foundations, named_question, research_foundations

# research.PLAIN_LANGUAGE without its terminology rule, which the script lane takes from the project (plain_language).
PLAIN_WORDING = fragment("plain_language")
MAX_REVIEW_REPAIRS = 3
# v4 (2026-12-23 review): the repair is told the quotation limit its check applies, and the clauses of a finding its
# passages do not cover.
STORY_REPAIR_VERSION = "story_review_repair.v4-limits"
# The script review of a story agent's episode adds the corpus rule (prompts/script_review_corpus.txt, D-182).
STORY_REVIEW_SUFFIX = "+corpus"
# A review of an episode whose findings hold clauses their passages do not cover also gets those and their rule
# (prompts/script_review_uncovered.txt). Only the call's tag names it: a verdict saved before stands.
UNCOVERED_SUFFIX = "+uncovered"
# A review of an episode told after the draft of an earlier one, some of whose turns were changed before it was published
# (prompts/script_review_earlier.txt, D-293).
EARLIER_SUFFIX = "+earlier"
# Attempts one episode's correction of a series review gets before its evidence check rejects it (repair_series).
SERIES_REPAIR_ATTEMPTS = 2
# A new issue on a segment no repair touched blocks a follow-up review only as one of these.
CRITICAL_BASIS = {"factual_error", "source_contradiction"}
# A point the review files as an advisory is its own verdict that the point does not block, and it stands, except for
# these categories: evidence and scope count as issues wherever the scope reaches them. Until 2026-10-04 every other
# category counted too, in a first review all of them: Ontologies ep_019 spent all three repairs on a closing-structure
# point its reviewer filed as an advisory in every round ("trimming is optional … do not block"). After a repair, what
# the review keeps of a previous issue as a note stays a note in these categories too (follow_up_scope, D-210).
STRICT_CATEGORIES = frozenset({"grounding", "scope"})
# The planner reads the editorial brief, not the whole project config. Its max_episode_minutes (30), the audio part
# length until 2026-10-04 and unused since, was taken by the model for an episode cap: it cut one long explanation
# into several 30-minute episodes (Transformer and Ontologies plans, 2026-10-02).
PLANNING_BRIEF = {"topic", "language", "audience_level", "prior_knowledge", "depth_request", "focus_questions",
                  "excluded_topics", "seed_people", "target_total_minutes", "series_goal"}


def goal_and_recency(config):
    """The series goal and the recency rule for prompts, only when the brief sets them (2026-09-30)."""
    return {key: getattr(config, key) for key in ("series_goal", "recency_months") if getattr(config, key) is not None}


def review_blocks(review):
    return any(issue.category not in NOTED_CATEGORIES for issue in review.issues)


def saved_verdict_stands(version, review=None):
    """Whether a saved script review verdict holds on resume: a story agent's episode is reviewed with the corpus rule
    (STORY_REVIEW_SUFFIX), and a verdict given with today's review and that rule stands. So does one given with an
    earlier version of RELAXED_REVIEW_VERSIONS when nothing in it blocks (``review``): that version's rule only lacked a
    way for a point to be a note, so its pass is today's pass; a blocking one is judged again by today's rule."""
    if version == SCRIPT_REVIEW_VERSION + STORY_REVIEW_SUFFIX:
        return True
    return (review is not None and not review_blocks(review) and
            version in {earlier + STORY_REVIEW_SUFFIX for earlier in RELAXED_REVIEW_VERSIONS})


# A probe row nobody has to read any more: answered by a supplement, or read and still a gap.
SETTLED_PROBES = frozenset({"resolved", "hits_read_confirmed"})


def source_limited(issue):
    """A point only research could fix (ScriptIssue.source_limit): a note in every round, never repaired. A grounding
    point never is one, since a repair can always cut or narrow a statement the sources do not hold."""
    return issue.source_limit and issue.category != "grounding"


def carried_runs(root, revision):
    """The run folders whose supplements a revision carries (scripting.revision_inputs, ``supplement_runs``): the
    published runs it revises, oldest first, so the sections the published episode tells from stay in its material
    and its review (2026-11-14 review: Geld S1 ep_002's revision lost Epley's Harvard study, fetched by the run that
    published it). Any other run, and a revision begun before, carries none."""
    return [manifest_path(root, run_id).parent for run_id in ((revision or {}).get("supplement_runs") or [])]


def changed_segments(before, after):
    """Segment IDs whose spoken text or references a repair changed, or that it added."""
    earlier = {s.segment_id: (s.speaker_id, s.text, s.knowledge_refs) for s in before.segments}
    return [s.segment_id for s in after.segments if earlier.get(s.segment_id) != (s.speaker_id, s.text, s.knowledge_refs)]


def follow_up_scope(review, previous, changed):
    """The issues a review after a repair may block on: those on a changed segment or on one a previous issue
    named, and a factual error or source contradiction anywhere. Every other point concerns a segment that
    passed the last review unchanged and becomes an advisory, so the review converges instead of finding new
    details in the same text each round (Ontologies, 2026-09-29: ep_005 reached fifteen reviews, each raising
    grounding points on other untouched segments). The code decides the scope; the review's basis only marks
    what is critical, and a missing basis counts as not critical.

    A whole-episode point (no segment) is in scope only as a repeat: the previous review raised a whole-episode
    point of its category. Until 2026-10-02 every such point was in scope, so a new whole-episode structure point
    in a later review blocked although no earlier review had raised it.

    A point the review itself files as an advisory stays one unless it concerns evidence or scope
    (STRICT_CATEGORIES): only such a point counts as an issue in scope. Not even then when it is what is left of a
    previous issue: an advisory of that issue's category on none but that issue's segments is the review's verdict
    that the issue is settled, since a previous issue still open is reported again in issues (D-210). Until
    2026-11-12 such a note counted too, and Geld S2 ep_013 stopped twice on a review that called chapter 4's density
    "a non-blocking note" in every round, its repairs spent on a point the review had let go."""
    watched = set(changed) | {key for issue in previous.issues for key in issue.segment_ids}
    episode_wide = {issue.category for issue in previous.issues if not issue.segment_ids}
    raised = {}
    for issue in previous.issues:
        raised.setdefault(issue.category, set()).update(issue.segment_ids)

    def in_scope(issue):
        return bool(set(issue.segment_ids) & watched) if issue.segment_ids else issue.category in episode_wide

    def residual(issue):
        """What the review kept of a previous issue as a note: its category, and only segments that issue named."""
        if not issue.segment_ids:
            return issue.category in episode_wide
        return issue.category in raised and set(issue.segment_ids) <= raised[issue.category]
    issues, advisories = [], []
    for index, issue in enumerate(review.issues):
        basis = review.issue_basis[index] if index < len(review.issue_basis) else None
        # A point only research could fix is a note in this round too (source_limited).
        blocking = (in_scope(issue) or basis in CRITICAL_BASIS) and not source_limited(issue)
        (issues if blocking else advisories).append(issue)
    for issue in review.advisories:
        # On a segment the repair touched or a previous issue named, an evidence or scope advisory counts as an issue,
        # unless it is what the review kept of a previous issue as a note or a point only research could fix; any
        # other stays an advisory.
        strict = (in_scope(issue) and issue.category in STRICT_CATEGORIES and not residual(issue)
                  and not source_limited(issue))
        (issues if strict else advisories).append(issue)
    return review.model_copy(update={"issues": issues, "advisories": advisories})


def unread_references(row):
    """The hits of a probe row nobody has read yet: all of them until a reader settled some."""
    return row.get("unread_references") or [hit["reference"] for hit in row["hits"]]


def render_probe_research_needed(questions, *, language):
    """research_needed.md for gaps with unread corpus hits, in the podcast's content language (D-153). The German
    ``why_needed`` in research_needed.json stays as it is, since the supplementary research reads it; this file says
    the same to the reader in the podcast's language."""
    why = lambda q: wording(language, "probe_needed_why", references=", ".join(q["references"]))
    return (f"# {wording(language, 'probe_needed_title')}\n\n" +
            "\n\n".join(f"- {q['question']}\n\n  {why(q)}" for q in questions) + "\n")


class ScriptRun:
    """State of one script run. ``dossier``, ``context`` and ``sources`` grow with foundation research."""

    def __init__(self, *, root, work, config, manifest, adapter, input_hash, research_id, dossier, discovery,
                 sources, context, episode, revision, execution, plan_only, previous_outline, outline_feedback,
                 series_review_version, text_generation, resume, style_notes="", probe_key=None,
                 speaking_rate=SPOKEN_WORDS_PER_MINUTE, episode_minutes=None, drafts=None):
        self.root, self.work, self.config, self.manifest, self.adapter = root, work, config, manifest, adapter
        self.input_hash, self.research_id, self.discovery = input_hash, research_id, discovery
        self.base_dossier, self.base_context, self.base_sources = dossier, context, sources
        self.dossier, self.context, self.sources = dossier, context, sources
        self.episode, self.revision, self.execution, self.plan_only = episode, revision, execution, plan_only
        self.previous_outline, self.outline_feedback = previous_outline, outline_feedback
        self.series_review_version, self.text_generation, self.resume = series_review_version, text_generation, resume
        self.central_question = config.central_question or config.topic
        self.style_notes = style_notes
        # The words a minute this run's lengths are written and checked at (scripting.speaking_rate, D-184).
        self.rate = speaking_rate
        # A new episode's own length instead of its outline's, bound in the inputs (story_agent.revision_entry, D-192).
        self.episode_minutes = episode_minutes
        # In a series written with overlap: the drafts of the episodes before this one (story_agent.earlier_scripts, D-293).
        self.drafts = drafts
        # The OpenRouter key for the Jev gap probe; only in memory, and only a run that asked for the probe uses it.
        self.probe_key = probe_key
        self._research_limits = None
        self._writer_checked = False

    # --- shared helpers -------------------------------------------------------------------------

    def limits(self):
        return effective_limits(self.work, self.config.research_limits, self.input_hash)

    def budget_now(self):
        """The run's budget.json as reserve_call reads it, under its lock: {} before the first call."""
        path = self.work / "budget.json"
        with file_lock(self.work / ".budget.lock", timeout=30):
            return json.loads(read_text(path)) if path.exists() else {}

    def terms(self):
        """The project's terminology rule (editorial.terminology): the machine-learning names only for such a topic.
        Until 2026-10-02 every script prompt named Query, Key and Value, also for the Asimov series."""
        return terminology(self.config.language, self.config.topic, self.central_question)

    def plain_language(self):
        """research.PLAIN_LANGUAGE with the project's terminology rule in place of the machine-learning one."""
        return self.terms() + TEACHING_SCOPE + PLAIN_WORDING

    def research_limits(self):
        """The limits the research run noted for the script (script_checks.research_limits), read once per run."""
        if self._research_limits is None:
            gate = manifest_path(self.root, self.research_id).parent / "research_quality_gate.json"
            saved = json.loads(gate.read_text(encoding="utf-8")) if gate.is_file() else {}
            self._research_limits = research_limits(saved if isinstance(saved, dict) else {}, self.base_dossier)
        return self._research_limits

    @cached_property
    def uncovered(self):
        """Per finding, the clauses of its statement the research's own review found not covered by the cited passages
        (research_quality.partly_supported): the agent and the script review are told them. Also for a dossier finished
        before it kept them itself; 2026-12-23 review: 2,381 published passages rest on such findings."""
        return partly_supported(self.base_dossier, manifest_path(self.root, self.research_id).parent)

    def stated_limits(self):
        """The research limits writing and the script review get: every one the research noted, except one whose gap
        probe row a supplementary research resolved, since the sources answer it after all (D-131). The rows settle in
        the teaching stage, before any episode is written."""
        path = self.probe_path()
        rows = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        resolved = {row["gap_id"] for row in rows if row.get("status") == "resolved"}
        return [limit for limit in self.research_limits() if gap_id(limit["text"]) not in resolved]

    def invoke(self, prompt, output_type, version, *, search=False, research=False):
        """One validated answer; a parsed answer the contract rejects is re-asked with the defects named. A project
        with a third host puts its cast before every call that is no search (cast.cast_note, D-179)."""
        # The pool applies the saved choice per call; supplementary research follows the subscription rule.
        self.adapter.require_key()
        if not (search or research):
            prompt = cast_note(self.config) + prompt

        def once(attempt):
            number = reserve_call(self.work, self.limits(), search=search,
                                  billed=self.adapter.billed(search or research))
            try:
                return self.adapter.structured(attempt, output_type, self.work / "calls" / f"call_{number:03d}",
                                               prompt_version=version, search=search, research=research)[0]
            except AppError as exc:
                # A call without any model response is not charged; rejected model work stays charged.
                if unanswered(exc):
                    refund_call(self.work, number, search=search)
                raise
            except BaseException:
                refund_call(self.work, number, search=search)
                raise
            finally:
                # The money of a billed call counts whatever became of its answer (D-148).
                settle_call(self.work, number)
        return re_asked(once, prompt)

    def selected(self):
        """The plan and the episodes of this run. An episode the story agent wrote with its own chapters
        (story/<episode_id>/entry.json) is that entry from then on, for the review and publishing; the plan file keeps
        the approved outline."""
        plan = SeriesPlan.model_validate_json((self.work / "series_plan.json").read_text(encoding="utf-8"))
        entries = [e for e in plan.episodes if not self.episode or e.episode_id == self.episode]
        return plan, [story_entry(self.work, entry) for entry in entries]

    def refresh_foundations(self, entries):
        """Apply verified supplementary research to the working dossier; returns the receipt files. A supplement is
        bound to its episode as the series plan has it, so an episode the story agent replanned (story_entry) is
        matched by the plan's entry (D-181; the lean research test of 2026-11-01 stopped on resume with
        invalid_supplement)."""
        plan = SeriesPlan.model_validate_json((self.work / "series_plan.json").read_text(encoding="utf-8"))
        planned = {entry.episode_id: entry for entry in plan.episodes}
        entries = [planned.get(entry.episode_id, entry) for entry in entries]
        self.dossier, self.context, self.sources, supplements = apply_foundations(
            self.root, self.work, self.config, entries, self.base_dossier, self.base_context, self.base_sources,
            carried=carried_runs(self.root, getattr(self, "revision", None)))
        return supplements

    def check_budget(self, entries):
        return ensure_script_budget(self.work, self.manifest, self.limits(), entries,
                                    series_review=bool(self.series_review_version) and self.episode is None
                                    and not self.plan_only, root=self.root)

    def check_writer(self, entries=()):
        """Before a stage's first paid call: the story agent, which writes every episode, has to be able to start
        (story_agent.require_writer), unless the episodes in ``entries`` are written already."""
        if self._writer_checked or self.manifest.stages["story"].status == "completed" or (
                entries and all(finished(self.work, entry.episode_id, "story") for entry in entries)):
            return
        require_writer(self)
        self._writer_checked = True

    def stages(self):
        return {"planning": self.planning, "teaching": self.teaching, "story": self.story, "review": self.review,
                "publish": self.publish}

    # --- planning -------------------------------------------------------------------------------

    def planning(self):
        self.check_budget([])
        self.check_writer()
        config, dossier = self.config, self.dossier
        brief = {key: value for key, value in config.model_dump(mode="json").items() if key in PLANNING_BRIEF}
        limits = self.research_limits()
        prompt = (instructions("series_plan", language=config.language) + " " + self.plain_language() +
                  instructions("series_plan_tail") + " " + instructions("series_plan_density") + "\n" +
                  json.dumps({"brief": {**brief, "central_question": self.central_question},
                              "dossier": planning_dossier(dossier),
                              "research_questions": [q.model_dump() for q in self.discovery.questions],
                              **({"research_limits": limits} if limits else {})}, ensure_ascii=False))
        if self.previous_outline is not None:
            prompt += "\n" + instructions("series_plan_revision") + "\n" + json.dumps(
                {"previous_outline": self.previous_outline, "feedback": self.outline_feedback}, ensure_ascii=False)
        signature = digest({"input": self.input_hash, "previous_outline": self.previous_outline,
                            "feedback": self.outline_feedback})
        plan = checked_series_plan(self.work, prompt, self.invoke, dossier, self.central_question, signature,
                                   allow_legacy=self.resume and self.previous_outline is None,
                                   limit_ids=[limit["limit_id"] for limit in limits], density=True)
        if self.episode and self.episode not in {e.episode_id for e in plan.episodes}:
            raise AppError("Gewünschte Folge kommt im Serienplan nicht vor.", code="unknown_episode", status="blocked")
        knowledge = KnowledgeModel(research_run_id=self.research_id, topic=dossier.topic,
            claims=dossier.findings, key_terms=[f.id for f in dossier.findings if f.kind == "definition"],
            mechanisms=[f.id for f in dossier.findings if f.kind == "mechanism"],
            examples=[f.id for f in dossier.findings if f.kind == "example" or f.illustration],
            counterpoints=[f.id for f in dossier.findings if f.kind == "limitation"],
            synthesis=dossier.synthesis, source_assessments=dossier.source_assessments,
            dependencies=plan.dependencies, uncertainties=dossier.open_questions +
            [c.gap for c in dossier.coverage if c.gap] +
            [r.explanation for r in dossier.synthesis if r.resolution == "unresolved"] +
            # The limits the script will state are probed like gaps, so an unread passage that answers one reaches the
            # supplementary research first (D-131). An assembled dossier has no open questions and, with every task
            # answered, no coverage gap: until 2026-10-04 its probe had nothing to search, and Jev never ran.
            [limit["text"] for limit in limits], editorial_priorities=plan.explanation_path)
        write_json(self.work / "series_plan.json", plan.model_dump())
        write_json(self.work / "knowledge_model.json", knowledge.model_dump())
        # The corpus probe is computed here, once per run, but declared by the teaching stage:
        # settling a row changes the file, and a changed planning output would re-run every stage.
        self.run_probes(plan)
        return [self.work / name for name in ("series_plan.json", "knowledge_model.json", "inputs.json",
                                              "script_request.json", "project_snapshot.yaml")]

    # --- teaching: story material and orientation -------------------------------------------------

    def teaching(self):
        """The story agent plans each episode itself (D-181): its teaching stage collects the story material of the
        cited sections, reads a story they only point to (research_story) and checks an orientation sheet; there is
        no teaching design since D-184."""
        plan, entries = self.selected()
        self.check_budget(entries)
        self.check_writer(entries)
        outputs = []
        for entry in entries:
            directory = self.work / "teaching" / entry.episode_id
            continuity = prerequisite_context(plan, entry, self.work)
            write_json(directory / "continuity.json", continuity)
            while True:
                teaching_sources = episode_sources(entry, self.dossier, self.context, self.sources)
                write_json(directory / "source_context.json", teaching_sources)
                try:
                    self.route_probe_gaps(entry)
                    # The story the cited sections tell (D-180).
                    story = story_material(self.config, entry, self.dossier, teaching_sources, self.invoke, directory)
                    if self.research_story(entry, entries, directory):
                        # The story research added sections: the material is collected again from them.
                        continue
                    files = [directory / "story_material.json",
                             *([directory / "story_research.json"] if (directory / "story_research.json").exists()
                               else []),
                             *orientation(self, entry, story, directory)]
                    break
                except AppError as exc:
                    if exc.code != "teaching_research_required":
                        raise
                    routed = exc.details.get("gap_ids", [])
                self.research_missing_foundations(entry, entries, routed)
            outputs.extend([*files, directory / "source_context.json", directory / "continuity.json"])
        supplements = self.refresh_foundations(entries)
        return [*outputs, *supplements, self.probe_path()]

    # --- gap probe ------------------------------------------------------------------------------

    def knowledge_gaps(self):
        """Every uncertainty the knowledge model carries into the script lane, keyed stably."""
        knowledge = json.loads((self.work / "knowledge_model.json").read_text(encoding="utf-8"))
        texts = [text for text in knowledge.get("uncertainties", []) if text and text.strip()]
        return {gap_id(text): text for text in dict.fromkeys(texts)}

    def single_group(self, entry):
        """This episode's findings whose evidence all comes from one known research group.

        Rows whose group is unknown stay in the research quality report; the writer and the
        reviewer only see findings they can attribute to a named group.
        """
        findings = [f for f in self.dossier.findings if f.id in entry.finding_ids]
        return [row for row in single_group_findings(findings, self.dossier.source_assessments)
                if row["research_group"]]

    def probe_path(self, entry=None):
        """One probe file per run. ``entry`` is accepted for callers written against the old
        per-episode file and ignored."""
        return self.work / "gap_probes.json"

    def jev_proposals(self, gaps):
        """Jev's candidate sections for every gap, from one scan of the corpus (jev.scan), at most jev.MAX_REQUESTS
        requests (D-172). The answers are kept in ``jev_scan.jsonl``, so a stop mid-scan resumes where it was;
        ``jev_probe.json`` reports progress and cost. What another script run of the same research already asked is
        read from its file (earlier_scans, jev.known_answers) and costs nothing again."""
        from .jev import JevClient, known_answers, scan
        report = self.work / "jev_probe.json"
        limit = self.limits().cost_usd
        if limit is not None:
            # Jev bills the OpenRouter key; with a money limit set, a reached limit stops before the scan (D-146). Read
            # under the budget's lock and through read_text, as reserve_call reads it: a sharing violation while a
            # parallel call rewrites budget.json read as nothing spent (2026-11-14 review).
            check_money(self.budget_now(), limit)
        state = {"status": "running", "done": 0, "total": 0}
        write_json(report, state)

        def progress(done, total):
            if done % 50 == 0 or done == total:
                write_json(report, {**state, "done": done, "total": total})
        try:
            found, summary = scan(JevClient(self.probe_key), self.sources, gaps, self.work / "jev_scan.jsonl",
                                  progress=progress, gap_terms=coverage_terms(self.dossier),
                                  known=known_answers(self.earlier_scans(), {s.id for s in self.base_sources.sources}))
        except AppError:
            write_json(report, {**state, "status": "stopped"})
            raise
        write_json(report, {**summary, "status": "completed", "gaps": len(gaps),
                            "proposals": sum(len(rows) for rows in found.values())})
        # The scan's money counts into the run's spending once it is complete (D-148).
        settle_external(self.work, "jev_probe", summary.get("cost_usd"))
        return found

    def earlier_scans(self):
        """The Jev answers the project's other script runs of this research keep, oldest run first: of every completed
        scan that asked the questions a scan asks today (JEV_PROBE_VERSION)."""
        from .jev import JEV_PROBE_VERSION

        def saved(work, name, key):
            return (read_optional_json(work / name) or {}).get(key)
        return [path for path in sorted((self.root / "runs").glob("run_*/jev_scan.jsonl")) if path.parent != self.work
                and saved(path.parent, "script_request.json", "research_run") == self.research_id
                and saved(path.parent, "jev_probe.json", "version") == JEV_PROBE_VERSION]

    def settled_before(self):
        """This episode's gaps that the runs a revision carries (carried_runs) have settled, by gap id: their
        supplements are this revision's material too, so a gap one of them read or resolved stands as it was settled
        and is not probed again.
        2026-12-23 review: every revision probed anew, so all four real ones researched settled gaps a second time, and
        a limit the published episode's supplement had answered came back as one to state."""
        settled = {}
        for work in carried_runs(self.root, self.revision):
            for row in read_optional_json(work / "gap_probes.json") or []:
                if isinstance(row, dict) and row.get("settled_by") == self.episode and row.get("status") in SETTLED_PROBES:
                    settled[row["gap_id"]] = row
        return settled

    def episode_source_ids(self, entry):
        """The sources this episode's findings cite; hits elsewhere are not its reading."""
        return {e.reference.split("#")[0] for f in self.dossier.findings if f.id in entry.finding_ids
                for e in f.evidence}

    def limit_episodes(self, plan=None):
        """``{gap id: [episode ids]}`` for every gap that is a research limit: the episodes that state it
        (script_checks.episode_limits). They read its hits wherever these lie (D-173): a resolved limit leaves every
        script (stated_limits), and a supplement may only extend the findings of the episode that reads it, so a
        limit resolved by any other episode left its own episode with neither the limit nor the answer (Orlagau,
        2026-10-09: 16 of the 19 gaps routed to ep_001 were limits of nine later episodes, all hit in the editions
        ep_001 cites)."""
        plan = plan or self.selected()[0]
        stating = {}
        for episode in plan.episodes:
            for limit in episode_limits(plan, episode, self.research_limits()):
                stating.setdefault(gap_id(limit["text"]), []).append(episode.episode_id)
        return stating

    @staticmethod
    def readers(row, held, owned, stating):
        """The episodes that read a probe row's hits in the sources ``held``: those stating its limit, else those of
        ``owned`` (episode id -> source ids) whose sources include one of them."""
        if row["gap_id"] in stating:
            return stating[row["gap_id"]]
        return [eid for eid, sources in owned.items() if held & sources]

    def run_probes(self, plan=None):
        """Probe the knowledge model's uncertainties once per run; afterwards the saved rows are the truth.

        Each row records ``owner_episodes``, the episodes that read its hits (readers): for a research limit the
        episodes stating it, for any other gap those whose sources hold a hit. A row with hits and no reader is
        ``hits_unowned``: nobody in this lane can be asked to read those sections, so it is reported at publish,
        never routed or blocking. Hits the research's readers already read are settled (settle_by_research), also
        in a file saved before that rule; settling again changes nothing, so a resume keeps the file.
        """
        path = self.probe_path()
        plan = plan or self.selected()[0]
        owned = {episode.episode_id: self.episode_source_ids(episode) for episode in plan.episodes}
        stating = self.limit_episodes(plan)
        if path.exists():
            saved = json.loads(path.read_text(encoding="utf-8"))
            rows = self.settle_by_research(saved, owned, stating)
            if rows != saved:
                write_json(path, rows)
            return rows
        gaps, before = self.knowledge_gaps(), self.settled_before()
        rows = [before[gap_id] for gap_id in gaps if gap_id in before]
        gaps = {gap_id: text for gap_id, text in gaps.items() if gap_id not in before}
        proposals = None
        if self.execution.jev_probe and gaps:
            try:
                proposals = self.jev_proposals(gaps)
            except AppError as exc:
                # On only by the German project's default: no key means the word search alone, not a stop.
                if exc.code != "openrouter_key_required" or not self.execution.jev_default:
                    raise
                write_json(self.work / "jev_probe.json", {"status": "skipped", "reason": "no_key"})
        for row in probe(self.sources, gaps, gap_terms=coverage_terms(self.dossier), proposals=proposals):
            owners = self.readers(row, hit_sources(row), owned, stating) if row["hits"] else []
            status = "hits_unowned" if row["hits"] and not owners else row["status"]
            rows.append({**row, "status": status, "owner_episodes": owners})
        rows = self.settle_by_research(rows, owned, stating)
        write_json(path, rows)
        return rows

    def research_reads(self):
        """Every section the research's question readers read; empty for research without a question ledger."""
        path = manifest_path(self.root, self.research_id).parent / "question_research/state.json"
        if not path.exists():
            return set()
        return {ref for row in read_value(path)["tasks"].values() for ref in row.get("read_refs", [])}

    def settle_by_research(self, rows, owned, stating):
        """A hit the research already read is not unread, as in the research lane's own closing probe
        (question_synthesis.probe_declared_gaps). A row keeps only its unread references and the episodes
        reading them; with every hit read it stands as ``hits_read_confirmed``, and with no reader left as
        ``hits_unowned`` (Ontologies, 2026-09-27: 102 of 140 hits had been read by the research, yet all 28
        gaps counted as unread and 18 went to the first episode's supplement)."""
        reads, settled = None, []
        for row in rows:
            if row["status"] == "hits_unread" and "research_read" not in row:
                reads = self.research_reads() if reads is None else reads
                read = [hit["reference"] for hit in row["hits"] if hit["reference"] in reads]
                if read:
                    row = {**settle(row, read_refs=read), "research_read": read}
                    if row["status"] == "hits_read_confirmed":
                        row["settled_by"] = "research"
                    else:
                        left = {reference.split("#")[0] for reference in row["unread_references"]}
                        row["owner_episodes"] = self.readers(row, left, owned, stating)
                        if not row["owner_episodes"]:
                            row["status"] = "hits_unowned"
            settled.append(row)
        return settled

    def routable_probes(self, entry):
        """Unread rows this episode reads: the research limits it states, and any other gap with an unread hit in
        its sources. Exactly what its supplement reads and exactly what its review waits for. A row settled by an
        earlier episode is not unread. Computed from the plan, not from ``owner_episodes``, so a probe file saved
        before D-173 routes by the same rule."""
        owned = {entry.episode_id: self.episode_source_ids(entry)}
        stating = self.limit_episodes()
        return [row for row in unread(self.run_probes())
                if entry.episode_id in self.readers(row, {reference.split("#")[0] for reference in unread_references(row)},
                                                    owned, stating)]

    def route_probe_gaps(self, entry):
        """Send gaps with unread corpus hits into the existing supplementary research path.

        Only the gaps this episode reads are routed (routable_probes): a research limit goes to the episode that
        states it, which reads the hit sections wherever they lie (pinned_sections), and another gap to an episode
        whose sources hold a hit; a series-wide gap about another episode's material has no place here.
        """
        routed = self.routable_probes(entry)
        if not routed:
            return
        directory = self.work / "teaching" / entry.episode_id
        questions = [{"question": row["text"], "kind": "evidence",
                      "why_needed": "Die Korpusprobe hat zu dieser gemeldeten Lücke passende, noch ungelesene "
                                    "Abschnitte gefunden: " + ", ".join(unread_references(row)) +
                                    ". Diese Abschnitte müssen gelesen werden, bevor die Lücke behauptet wird.",
                      "references": unread_references(row)}
                     for row in routed]
        write_json(directory / "research_needed.json", {"episode_id": entry.episode_id, "questions": questions,
                                                        "gap_ids": [row["gap_id"] for row in routed]})
        atomic_text(directory / "research_needed.md",
                    render_probe_research_needed(questions, language=self.config.language))
        raise AppError("Gemeldete Lücken haben ungelesene Abschnitte im Korpus: " +
                       f"{directory / 'research_needed.md'}",
                       code="teaching_research_required", status="blocked",
                       details={"gap_ids": [row["gap_id"] for row in routed]})

    def pinned_sections(self, gap_ids):
        """The full text of every section the probe matched for the routed gaps and nobody has read yet."""
        wanted = {reference for row in self.run_probes() if row["gap_id"] in set(gap_ids)
                  for reference in unread_references(row)}
        pinned = []
        for source in self.sources.sources:
            sections = [{"reference": f"{source.id}#{s.id}", "text": s.text, "page": s.page}
                        for s in source.sections if f"{source.id}#{s.id}" in wanted]
            if sections:
                # ``citation`` as in script_checks.episode_sources: a provided work is no note of the editor's.
                pinned.append({"source_id": source.id, "title": source.title, "url": source.final_url,
                               **({"citation": source.citation} if source.citation else {}),
                               "total_sections": len(source.sections), "sections": sections})
        return pinned

    def settle_probe_gaps(self, entry, gap_ids, supplement):
        """Record what the supplement did with each routed gap; returns the ids it settled.

        A gap the supplement answered is ``resolved``. A gap it lists in ``remaining_gaps`` is
        ``hits_read_confirmed``: ``validate_supplement`` has already checked that every pinned
        section was in the reader's context, so the confirmation is an informed one. A reason the
        supplement wrote after the question is kept as ``confirmation_note``.
        """
        if not gap_ids:
            return []
        texts = [row["text"] for row in self.run_probes() if row["gap_id"] in set(gap_ids)]
        answered = {named_question(q, texts)[0] for answer in supplement.explanations for q in answer.questions}
        confirmed = dict(named_question(gap, texts) for gap in supplement.remaining_gaps)
        rows, settled = [], []
        for row in self.run_probes():
            if row["gap_id"] in set(gap_ids) and row["status"] == "hits_unread":
                # A question answered in part and still named a gap stands as a confirmed gap, not as resolved.
                if row["text"] in answered and row["text"] not in confirmed:
                    row = settle(row, resolved=True)
                elif row["text"] in confirmed:
                    row = settle(row, read_refs=[hit["reference"] for hit in row["hits"]])
                    if confirmed[row["text"]]:
                        row["confirmation_note"] = confirmed[row["text"]]
                if row["status"] != "hits_unread":
                    row["settled_by"] = entry.episode_id
                    settled.append(row["gap_id"])
            rows.append(row)
        write_json(self.probe_path(), rows)
        request = self.work / "teaching" / entry.episode_id / "research_needed.json"
        if request.exists():
            saved = json.loads(request.read_text(encoding="utf-8"))
            if set(saved.get("gap_ids", [])) == set(gap_ids) <= set(settled):
                write_json(request, {**saved, "resolved": True})
        return settled

    def research_story(self, entry, entries, directory):
        """Read the stories the episode's sections only point to (narration.missing_stories), once per episode and
        before its design, through the supplementary research; True when it added sources to collect material from.

        A story is no teaching foundation: when the research finds nothing, refuses its answer or has no supplement left,
        that is recorded in story_research.json and the episode goes on with the material it has. A stop for quota or
        budget ends the call as everywhere else, and the resume carries on with the saved request."""
        marker = directory / "story_research.json"
        missing = missing_stories(directory)
        if not missing or marker.exists():
            return False
        request = directory / "research_needed.json"
        saved = read_optional_json(request) or {}
        if saved and not saved.get("resolved") and not saved.get("story"):
            # An open teaching gap of this episode comes first; its research and design run as before.
            return False
        questions = [{"question": story["question"], "why_needed": story["why_needed"], "kind": "evidence"}
                     for story in missing]
        write_json(request, {"episode_id": entry.episode_id, "questions": questions, "story": True})
        write_json(self.work / "progress.json", {"phase": "foundation_research", "episode_id": entry.episode_id})
        observer = run_observer.get()
        if observer:
            observer(self.manifest)
        try:
            supplement = research_foundations(self.root, self.work, self.config, entry, self.base_dossier, self.invoke,
                                              current_dossier=self.dossier, known_sources=self.sources, optional=True)
            status, reason = ("added" if supplement.explanations else "not_found"), ""
        except AppError as exc:
            if exc.code not in STORY_RESEARCH_SETTLED:
                raise
            status, reason = "refused", str(exc)
        finally:
            write_json(self.work / "progress.json", {})
            if observer:
                observer(self.manifest)
        write_json(marker, {"status": status, "questions": [story["question"] for story in missing],
                            **({"reason": reason} if reason else {})})
        write_json(request, {"episode_id": entry.episode_id, "questions": questions, "story": True, "resolved": True})
        if status != "added":
            return False
        self.refresh_foundations(entries)
        return True

    def research_missing_foundations(self, entry, entries, routed=()):
        """One bounded supplementary research pass; stop when it adds no evidence.

        ``routed`` are the probe gaps this pass was asked to read. Settling one of them is
        progress in itself, even when the supplement adds no finding because the gap stands.
        """
        previous = digest({"dossier": self.dossier.model_dump(), "context": self.context})
        write_json(self.work / "progress.json", {"phase": "foundation_research", "episode_id": entry.episode_id})
        observer = run_observer.get()
        if observer:
            observer(self.manifest)
        try:
            supplement = research_foundations(self.root, self.work, self.config, entry, self.base_dossier, self.invoke,
                                              current_dossier=self.dossier, pinned=self.pinned_sections(routed),
                                              known_sources=self.sources)
        finally:
            write_json(self.work / "progress.json", {})
            if observer:
                observer(self.manifest)
        self.refresh_foundations(entries)
        settled = self.settle_probe_gaps(entry, list(routed), supplement)
        if not settled and previous == digest({"dossier": self.dossier.model_dump(), "context": self.context}):
            raise AppError("Die Lehrprüfung meldet erneut eine bereits recherchierte Frage. "
                           "Der Abgleich zwischen Belegen und Lehrkonzept muss geprüft werden; "
                           "der Auftrag bleibt gespeichert.", code="teaching_research_required", status="blocked")

    # --- writing --------------------------------------------------------------------------------

    def source_sections(self, entry, sources=None):
        """The source section references a review of ``entry`` is given, and each finding's anchors among them."""
        sources = sources if sources is not None else self.review_sources(entry)
        sections = {section["reference"] for document in sources for section in document["sections"]}
        cited = set(episode_findings(entry))
        anchors = {f.id: [e.reference for e in f.evidence if e.reference in sections]
                   for f in self.dossier.findings if f.id in cited}
        return sections, anchors

    def review_sources(self, entry):
        """The passages a review of ``entry`` is given: the episode's, and for a story agent's episode also the corpus
        sections it recorded using (story/<episode_id>/sources_used.json), so a scene it found there is checked
        against its section instead of standing as unsupported (D-181)."""
        sources = episode_sources(entry, self.dossier, self.context, self.sources)
        given = {document["source_id"]: document for document in sources}
        for document in used_documents(self.work / "story" / entry.episode_id, self.root)[0]:
            known = given.get(document["source_id"])
            if known is None:
                sources.append(document)
                continue
            present = {section["reference"] for section in known["sections"]}
            known["sections"] = [*known["sections"],
                                 *(section for section in document["sections"] if section["reference"] not in present)]
        return sources

    def script_errors(self, draft, entry, *, corpus=True, before=None):
        """validate_script, and the quotation rule as the session's own check counts it (story_agent.draft_errors): at
        most 25 words of one source per episode, over the corpus sections the agent used and, for an assembled dossier,
        the passages it was given (script_checks.quotation_errors).

        A draft saved while the given passages alone were counted is held to that count (``corpus`` false), so no
        saved draft is stranded; and a repair of ``before`` is not refused for a source that draft already quoted too
        long, in segments the repair may not touch."""
        errors = validate_script(draft, entry, roles=host_roles_of(getattr(self, "config", None)),
                                 rate=getattr(self, "rate", SPOKEN_WORDS_PER_MINUTE),
                                 floor_words=revision_floor(getattr(self, "revision", None), entry.episode_id))
        if self.dossier.assembled:
            quotable = self.review_sources(entry) if corpus else episode_sources(
                entry, self.dossier, self.context, self.sources)
        else:
            quotable = used_documents(self.work / "story" / entry.episode_id, self.root)[0] if corpus else []
        over = {error.split(":", 1)[0] for error in quotation_errors(before, quotable)} if before is not None else set()
        errors += [error for error in quotation_errors(draft, quotable) if error.split(":", 1)[0] not in over]
        cited = [(segment.segment_id, ref) for segment in draft.segments for ref in segment.source_refs]
        if cited:
            # The sections the review is given: the findings' passages and those the agent recorded using (D-182).
            known = self.source_sections(entry)[0]
            errors += [f"{segment_id}: source_refs names {ref}, which is no section of this episode's passages or of "
                       "sources_used.json." for segment_id, ref in cited if ref not in known]
        return errors

    def story(self):
        """The story stage of a run written by the story agent (story_agent.write_episode, D-181): one session per
        episode, from the approved outline's entry."""
        plan, _ = self.selected()
        entries = [e for e in plan.episodes if not self.episode or e.episode_id == self.episode]
        self.check_budget(entries)
        return run_episode_stage(entries, lambda entry: story_episode(self, plan, entry),
                                 workers=self.execution.text_workers, work=self.work, stage="story")

    def story_for(self, entry):
        """The episode's story material as the teaching stage collected it (narration.story_material)."""
        path = self.work / "teaching" / entry.episode_id / "story_material.json"
        return json.loads(path.read_text(encoding="utf-8")).get("items", []) if path.is_file() else []

    # --- reviews --------------------------------------------------------------------------------

    def review_episode(self, plan, entry):
        dossier, work = self.dossier, self.work
        # A gap whose corpus hits nobody read must not be carried into a published script.
        # The teaching stage routes such gaps; reaching the review with one is a defect. The
        # guard has the routing scope (routable_probes): a gap another episode reads is not this
        # one's reading, and blocking on it could never be resolved here.
        probes = self.run_probes()
        blocking = self.routable_probes(entry)
        if blocking:
            raise AppError("Gemeldete Lücken haben ungelesene Abschnitte im Korpus: " +
                           "; ".join(row["text"] for row in blocking),
                           code="research_gap_unread", status="blocked")
        # What of the drafts this episode was told after was changed before the listeners heard it (D-293).
        earlier = earlier_changes(self.root, work, entry.episode_id)
        # A story agent's draft is reviewed as written: its run has no polishing (D-181).
        draft_file = work / "drafts" / f"{entry.episode_id}.json"
        original_draft = json.loads(draft_file.read_text(encoding="utf-8"))
        draft = EpisodeScript.model_validate_json(draft_file.read_text(encoding="utf-8"))
        checkpoint = work / "reviews" / f"{entry.episode_id}_checkpoint.json"
        signature = script_review_signature(self.input_hash, file_hash(draft_file), plan, entry, work)
        # ``previous``: the draft and review before the last repair, which scope the review after it.
        # ``passed``: the latest draft whose review left nothing blocking, kept if a later repair breaks it.
        result, repairs, previous, passed = None, 0, None, None
        if checkpoint.exists():
            saved = json.loads(checkpoint.read_text(encoding="utf-8"))
            if saved.get("input_hash") == signature:
                draft = EpisodeScript.model_validate(saved["draft"])
                repairs = saved["repairs"]
                previous, passed = saved.get("previous"), saved.get("passed")
                result = ScriptReview.model_validate(saved["review"]) if saved["review"] else None
                # Reassess an older verdict after a review-policy fix, keeping the
                # latest corrected script and consumed repair allowance intact.
                if saved.get("editorial_review_version") != EDITORIAL_REVIEW_VERSION:
                    result = None
                if not saved_verdict_stands(saved.get("script_review_version"), result):
                    result = None
                if dossier.evidence_version and saved.get("evidence_review_version") != EVIDENCE_VERSION:
                    result = None
                if saved.get("earlier_changes") != (digest(earlier) if earlier else None):
                    # An earlier episode was revised since: the verdict did not know what it says now.
                    result = None
                if result is None:
                    # A pass judged by the rule just set aside is no pass of today's: kept, it was restored after
                    # today's review blocked and its repairs failed, and published with the old verdict (2026-11-14
                    # review).
                    passed = None
                if self.script_errors(draft, entry, corpus=False):
                    raise AppError("Gespeicherter Review-Entwurf ist ungültig.", code="invalid_script", status="blocked")
        if result is None and repairs == 0 and previous is None:
            # The agent's draft as it reached the review: held to the run's own checks of it (structure, citations,
            # the quotation limit, the sections the review is given), not only to the session's (2026-11-14 review:
            # the session's final check read files the session could write).
            # A draft accepted before its session counted the material and the corpus together names no version.
            counted = "version" in (read_optional_json(draft_file.with_suffix(".checkpoint.json")) or {})
            errors = self.script_errors(draft, entry, corpus=counted)
            if errors:
                raise AppError("Die Fassung des Erzähl-Agenten verletzt die Skriptprüfungen: " + " ".join(errors),
                               code="story_agent_failed", status="blocked")

        def save():
            write_json(checkpoint, {"input_hash": signature, "draft": draft.model_dump(),
                                   "review": result.model_dump() if result else None, "repairs": repairs,
                                   "editorial_review_version": EDITORIAL_REVIEW_VERSION,
                                   "script_review_version": SCRIPT_REVIEW_VERSION + STORY_REVIEW_SUFFIX,
                                   "evidence_review_version": EVIDENCE_VERSION,
                                   **({"earlier_changes": digest(earlier)} if earlier else {}),
                                   "previous": previous, "passed": passed})

        def check():
            nonlocal passed
            follow_up = None
            if previous:
                follow_up = (ScriptReview.model_validate(previous["review"]),
                             changed_segments(EpisodeScript.model_validate(previous["draft"]), draft))
            reviewed = self.review_script(plan, entry, draft, original_draft, probes, follow_up=follow_up, earlier=earlier)
            if not review_blocks(reviewed):
                passed = {"draft": draft.model_dump(), "review": reviewed.model_dump()}
            return reviewed

        if result is not None:
            try:
                drift = validate_claim_checks(result, draft, dossier.findings, required=bool(dossier.evidence_version),
                                              sections=self.source_sections(entry)[0])
            except AppError:
                # Saved before its check ran: reviewed again instead of stopping every resume here.
                result = passed = None
            else:
                for issue in drift:
                    if issue not in result.issues and issue not in result.advisories:
                        result.issues.append(issue)
        if result is None:
            result = check()
            save()
        # A story agent's draft is repaired only for what blocks (grounding, scope, structure), and only where the
        # review points (story_repair): clarity, depth and dialogue notes stay notes, so the telling the agent built
        # is not rewritten by a reviewer (D-181).
        while result.issues and repairs < MAX_REVIEW_REPAIRS and review_blocks(result):
            previous = {"draft": draft.model_dump(), "review": result.model_dump()}
            draft = self.story_repair(plan, entry, draft, result)
            repairs += 1
            result = None
            save()
            result = check()
            save()
        if review_blocks(result) and passed:
            # A repair made for clarity or depth points broke the evidence of a draft that had passed it: that
            # draft stands with its points, and the set-aside draft and review are kept beside it.
            write_json(work / "reviews" / f"{entry.episode_id}_kept_draft.json",
                       {"set_aside": {"draft": draft.model_dump(), "review": result.model_dump()}, "repairs": repairs})
            draft, result = EpisodeScript.model_validate(passed["draft"]), ScriptReview.model_validate(passed["review"])
            save()
        # A correction the series review adopted for exactly this draft is what stands (series_adoption).
        adopted = series_adoption(work, entry.episode_id, draft.model_dump())
        report = work / "reviews" / f"{entry.episode_id}.json"
        write_json(report, adopted["review"] if adopted else result.model_dump())
        # Repairs spent and only clarity, depth or dialogue left: the script stands, the points stay in its review
        # report, and the user reads them before approving audio. Grounding, scope and structure keep stopping the
        # run (the user's choice, 2026-09-29: Ontologies episodes 2 and 4 held only listener-clarity points).
        # Advisories, the points a follow-up review found outside its scope, are reported the same way.
        if review_blocks(result):
            raise AppError("Skriptreview meldet weiterhin Einwände; Reviewbericht prüfen.",
                           code="script_review_failed", status="blocked")
        if result.issues or result.advisories:
            write_json(work / "reviews" / f"{entry.episode_id}_accepted_notes.json",
                       [i.model_dump() for i in [*result.issues, *result.advisories]])
        reviewed_file = work / "reviewed" / f"{entry.episode_id}.json"
        # A story agent's episode has no teaching design to assess (D-181): its teaching report says so.
        teaching_report_file = work / "reviews" / f"{entry.episode_id}_teaching.json"
        write_json(teaching_report_file, {"status": "not_applicable", "reason": "story_agent"})
        write_json(reviewed_file, adopted["draft"] if adopted else draft.model_dump())
        return [reviewed_file, report, teaching_report_file]

    def story_repair(self, plan, entry, draft, review):
        """A story agent's draft repaired for the review's blocking issues, from the agent's material, changing only
        the segments they name and their neighbours (narration.with_neighbours, scope_errors): the lab's polish and
        review rewrote the narrative drafts and lost their pair comparisons (2026-10-27, D-181)."""
        from .story_agent import material
        blocking = [issue for issue in review.issues if issue.category not in NOTED_CATEGORIES]
        # A blocking issue that names no segment concerns the whole episode, such as its length: limited to named
        # segments it could never be repaired, and the lean research test of 2026-11-01 spent all three repairs on one.
        allowed = ({segment.segment_id for segment in draft.segments} if any(not issue.segment_ids for issue in blocking)
                   else with_neighbours(draft, {key for issue in blocking for key in issue.segment_ids}))
        material_data, _ = material(self, plan, entry)
        # The corpus sections the agent used, which the review was given too (review_sources).
        material_data["sections"] += [section for document in used_documents(self.work / "story" / entry.episode_id,
                                                                             self.root)[0]
                                      for section in document["sections"]]
        prompt = instructions("story_review_repair") + "\n" + json.dumps(
            {"material": material_data, "draft": draft.model_dump(), "review": review.model_dump(),
             "editable_segments": sorted(allowed)}, ensure_ascii=False)

        def check(answer):
            errors = [*self.script_errors(answer, entry, before=draft), *scope_errors(draft, answer, allowed)]
            if errors:
                write_json(self.work / f"{entry.episode_id}_review_errors.json", errors)
                raise AppError("Die Reparatur verletzt ihre Vorgaben. " + " ".join(errors), code="invalid_script",
                               status="blocked")
        # References added to or dropped from a segment no issue names are put back before the scope check.
        return corrected_call(lambda *args, **kwargs: unnamed_refs_kept(draft, self.invoke(*args, **kwargs), allowed),
                              prompt, EpisodeScript, STORY_REPAIR_VERSION, check)

    def review_script(self, plan, entry, draft, original_draft, probes, follow_up=None, earlier=()):
        """One evidence-bound script review call, with its deterministic claim checks. ``follow_up`` is the review
        before a repair and the segments the repair changed; the review then blocks only within follow_up_scope.
        ``earlier`` lists what changed in the drafts the episode was told after (story_agent.earlier_changes)."""
        config, dossier, work = self.config, self.dossier, self.work
        required = bool(dossier.evidence_version)
        ids = {s.segment_id for s in draft.segments}
        sources = self.review_sources(entry)
        sections, anchors = self.source_sections(entry, sources)

        def well_formed(answer):
            validate_claim_checks(answer, draft, dossier.findings, required=required, sections=sections)
            unknown = sorted({key for issue in [*answer.issues, *answer.advisories] for key in issue.segment_ids} - ids)
            if unknown:
                raise AppError("Review verweist auf unbekannte Segmente: " + ", ".join(unknown) + ".",
                               code="invalid_model_output", status="blocked")
            # A previous issue repeated word for word is its own basis; any new one needs every issue's basis.
            fresh = [issue for issue in answer.issues if follow_up and issue not in follow_up[0].issues]
            if fresh and len(answer.issue_basis) != len(answer.issues):
                raise AppError("Give issue_basis for every issue, in the same order: previous, changed, factual_error "
                               "or source_contradiction. Move every other point about an unchanged segment to advisories.",
                               code="invalid_model_output", status="blocked")

        payload = {"brief": {"audience": config.audience_level, "depth": config.depth_request,
                             "style_notes": self.style_notes, **goal_and_recency(config)},
                   "host_roles": host_roles(self.config), "original_draft": original_draft,
                   "metrics": script_metrics(draft, self.rate), "dialogue_shape": dialogue_shape(draft),
                   "episode": entry.model_dump(), "script": draft.model_dump(),
                   "series_context": episode_series_context(plan, entry),
                   "prerequisite_context": prerequisite_context(plan, entry, work),
                   "gap_probes": statuses(probes),
                   "single_group_findings": self.single_group(entry),
                   "findings": [f.model_dump() for f in dossier.findings if f.id in episode_findings(entry)],
                   "synthesis": [r.model_dump() for r in dossier.synthesis if set(r.finding_ids) & set(episode_findings(entry))],
                   "sources": sources}
        limits = episode_limits(plan, entry, self.stated_limits())
        if limits:
            # The limits the writer was asked to state back such a statement, as a gap probe backs an absence claim.
            payload["research_limits"] = limits
        # A story agent's segments may cite the corpus sections they tell from (Segment.source_refs, D-182).
        task = instructions("script_review") + " " + instructions("script_review_corpus")
        version = SCRIPT_REVIEW_VERSION + STORY_REVIEW_SUFFIX
        uncovered = {f["id"]: self.uncovered[f["id"]] for f in payload["findings"] if self.uncovered.get(f["id"])}
        if uncovered:
            payload["not_covered_by_source"] = uncovered
            task, version = task + " " + instructions("script_review_uncovered"), version + UNCOVERED_SUFFIX
        if earlier:
            payload["earlier_changes"] = list(earlier)
            task, version = task + " " + instructions("script_review_earlier"), version + EARLIER_SUFFIX
        if follow_up:
            # A drift issue is judged again by this review's claim check of its segment, not handed over to be reported
            # again: copied back as a previous issue, a correct segment stayed blocked round after round (2026-10-03).
            payload["previous_issues"] = [issue.model_dump() for issue in follow_up[0].issues if not is_claim_drift(issue)]
            payload["changed_segments"] = follow_up[1]
            task, version = task + " " + instructions("script_review_followup"), version + "+followup"
        # Two receipt slips are read as meant (settle_receipts) instead of re-asking the whole review.
        reviewed = corrected_call(lambda *args, **kwargs: settle_receipts(self.invoke(*args, **kwargs), draft, anchors),
            self.terms() + TEACHING_SCOPE + CONTINUITY + EPISODE_FRAMING + LISTENABILITY + SCRIPT_EVIDENCE_INSTRUCTIONS +
            task + "\n" + json.dumps(payload, ensure_ascii=False),
            ScriptReview, version, well_formed)
        # The drift receipts become issues; well_formed accepted their shape, so this cannot raise.
        reviewed.issues.extend(validate_claim_checks(reviewed, draft, dossier.findings, required=required,
                                                     sections=sections))
        reviewed.limitations.extend(note for note in source_corrections(reviewed) if note not in reviewed.limitations)
        if follow_up:
            return follow_up_scope(reviewed, *follow_up)
        # A first review has no scope: an evidence or scope point it set aside as an advisory counts as an issue. Any
        # other advisory is the review's own verdict that the point does not block; it is reported as a note. A point
        # only research could fix is a note either way (source_limited).
        strict = [issue for issue in reviewed.advisories
                  if issue.category in STRICT_CATEGORIES and not source_limited(issue)]
        return reviewed.model_copy(update={
            "issues": [*(issue for issue in reviewed.issues if not source_limited(issue)), *strict],
            "advisories": [*(issue for issue in reviewed.issues if source_limited(issue)),
                           *(issue for issue in reviewed.advisories if issue not in strict)],
            "issue_basis": []})

    def repair_series(self, plan, grouped):
        """Rewrite the segments a failing series check cites, then review the result again.

        Three calls per affected episode: one scoped repair (story_repair), one script review, and the shared series
        re-check.

        An adopted repair replaces both ``reviewed/<ep>.json`` and ``reviews/<ep>.json``; the
        review of the text before the repair is kept as ``reviews/<ep>_before_series_repair.json``,
        and ``reviews/<ep>_series_adopted.json`` binds the correction to the episode review's draft.
        A rejected repair changes neither and is saved as ``reviews/<ep>_series_repair_rejected.json``.
        """
        entries = {entry.episode_id: entry for entry in plan.episodes}
        tasks = [(entries[episode_id], issues) for episode_id, issues in grouped.items() if episode_id in entries]

        def correct(entry, issues):
            """One episode's correction and its scoped review; the caller decides whether it is adopted."""
            episode_id = entry.episode_id
            token = CALL_SUBJECT.set(episode_id)
            # A story agent's episode is held to its own chapters, and corrected as its review repairs are.
            entry = story_entry(self.work, entry)
            try:
                reviewed_file = self.work / "reviewed" / f"{episode_id}.json"
                draft = EpisodeScript.model_validate_json(reviewed_file.read_text(encoding="utf-8"))
                review = ScriptReview(issues=issues, limitations=[
                    "Cross-episode correction from the series review; the episode's own review passed before."])
                probes = json.loads(self.probe_path(entry).read_text(encoding="utf-8")) if self.probe_path(entry).exists() else []
                # A correction whose evidence check still objects gets one more attempt against those objections, as the
                # episode review's repairs do (Ontologies ep_008, 2026-09-29: the single attempt restated an absence claim
                # the check then named with its fix, and the whole series stopped).
                asked, current = review, draft
                for _ in range(SERIES_REPAIR_ATTEMPTS):
                    # Kept per round (a fresh-attempts approval sets the round aside and starts a new one), so a stop
                    # during the check that follows does not ask the correction again.
                    kept = self.work / "reviews" / "series_corrections" / (
                        f"{episode_id}_{len(list(self.work.glob('series_repair_superseded_*.json'))):02d}_"
                        f"{digest({'draft': current.model_dump(), 'review': asked.model_dump()})[:16]}.json")
                    if kept.exists():
                        repaired = EpisodeScript.model_validate_json(kept.read_text(encoding="utf-8"))
                    else:
                        # Until 2026-11-01 a story run's correction called the writing prompt, which reads a teaching
                        # design such a run never has, and stopped with FileNotFoundError (D-184).
                        repaired = self.story_repair(plan, entry, current, asked)
                        write_json(kept, repaired.model_dump())
                    # Scoped like every review after a repair: the issues it answered and the segments it changed.
                    checked = self.review_script(plan, entry, repaired, draft.model_dump(), probes,
                                                 follow_up=(asked, changed_segments(current, repaired)))
                    if not review_blocks(checked):
                        break
                    # The next attempt answers the check's objections and keeps the series issue it was made for;
                    # until 2026-10-02 it saw only the objections, and a correction that satisfied them lost the point.
                    asked, current = checked.model_copy(update={"issues": [
                        *checked.issues, *(issue for issue in review.issues if issue not in checked.issues)]}), repaired
                return repaired, checked
            finally:
                CALL_SUBJECT.reset(token)

        # The episodes of one round are corrected at once in a parallel run (2026-09-29: one after another, a round
        # over five episodes took about an hour). Every correction finishes before any outcome is written.
        outcomes = {}
        workers = min(self.execution.text_workers, len(tasks)) or 1
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="series") as pool:
            futures = {entry.episode_id: pool.submit(copy_context().run, correct, entry, issues) for entry, issues in tasks}
            for episode_id, future in futures.items():
                try:
                    outcomes[episode_id] = future.result()
                except Exception as exc:  # noqa: BLE001 -- kept until the others are adopted, then raised
                    outcomes[episode_id] = exc
        changed, rejections = False, []
        for episode_id, outcome in outcomes.items():
            if isinstance(outcome, Exception):
                continue
            repaired, checked = outcome
            if review_blocks(checked):
                # The rejected text is not adopted: ``reviewed/`` and ``reviews/`` keep the pair
                # the episode review passed, and the rejection is saved next to them.
                rejected = self.work / "reviews" / f"{episode_id}_series_repair_rejected.json"
                write_json(rejected, {"review": checked.model_dump(), "draft": repaired.model_dump()})
                rejections.append(rejected.relative_to(self.root).as_posix())
                continue
            # ``reviews/<ep>.json`` is what publish reports next to the script hash, so it must
            # judge the text that is published. The review of the pre-repair text stays beside it.
            review_file = self.work / "reviews" / f"{episode_id}.json"
            before = self.work / "reviews" / f"{episode_id}_before_series_repair.json"
            if not before.exists():
                before.write_bytes(review_file.read_bytes())
            # Bound to the episode review's own final draft, so a resume of the review stage keeps the correction.
            base = json.loads((self.work / "reviews" / f"{episode_id}_checkpoint.json").read_text(encoding="utf-8"))["draft"]
            write_json(self.work / "reviews" / f"{episode_id}_series_adopted.json",
                       {"base": digest(base), "draft": repaired.model_dump(), "review": checked.model_dump()})
            write_json(review_file, checked.model_dump())
            write_json(self.work / "reviewed" / f"{episode_id}.json", repaired.model_dump())
            changed = True
        failure = next((outcome for outcome in outcomes.values() if isinstance(outcome, Exception)), None)
        # A rejection is the round's decision (series_review.resumable) and goes first. Raised after another episode's
        # timeout, it was forgotten: the resume checked the kept correction again and could adopt it unasked (2026-10-02).
        if failure is not None and not rejections:
            raise failure
        if rejections:
            raise AppError("Die Korrektur der Serienprüfung hat die Belegprüfung nicht bestanden; "
                           f"{'der Bericht ist' if len(rejections) == 1 else 'die Berichte sind'} gespeichert: "
                           f"{', '.join(rejections)}. "
                           "„Mit neuen Anläufen fortsetzen“ prüft die Serie mit dem heutigen Stand neu und gibt der "
                           "Korrektur eine neue Runde.", code="script_review_failed", status="blocked")
        return reviewed_scripts(self.work, plan, self.episode) if changed else None

    def review(self):
        plan, entries = self.selected()
        self.check_budget(entries)
        outputs = run_episode_stage(entries, lambda entry: self.review_episode(plan, entry),
                                    workers=self.execution.text_workers, work=self.work, stage="review")
        if self.series_review_version:
            outputs.extend(assess_series(self.work, self.config, plan, reviewed_scripts(self.work, plan, self.episode),
                                         self.input_hash, self.invoke,
                                         repair=lambda grouped: self.repair_series(plan, grouped)))
        return outputs

    # --- publishing -----------------------------------------------------------------------------

    def publish(self):
        plan, entries = self.selected()
        series_report = None
        if self.series_review_version:
            scripts = reviewed_scripts(self.work, plan, self.episode)
            series_report = load_series_review(self.work, plan, scripts, self.input_hash)
            require_passing_series(series_report)
        return publish_scripts(self.root, self.work, plan=plan, entries=entries, dossier=self.dossier, sources=self.sources,
            config=self.config, research_id=self.research_id, manifest=self.manifest,
            input_hash=self.input_hash, text_generation=self.text_generation, series_report=series_report)
