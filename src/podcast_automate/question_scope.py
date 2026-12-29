"""Review task scope before reading; split obligations without enlarging the brief."""
from __future__ import annotations

from collections import Counter

from pydantic import Field

from .prompts import instructions
from .errors import AppError
from .models import Contract, NonEmpty
from .research_tasks import QuestionPlan, QuestionTask
from .storage import digest

SCOPE_INSTRUCTIONS = instructions("scope_instructions")


class FocusedPart(Contract):
    question: NonEmpty
    criterion_indices: list[int] = Field(min_length=1)
    acceptance: list[NonEmpty] = Field(min_length=1, max_length=6)
    queries: list[NonEmpty] = Field(min_length=1, max_length=4)
    key_terms: list[NonEmpty] = Field(max_length=6)


class ScopeDecision(Contract):
    task_id: str
    reason: NonEmpty
    parts: list[FocusedPart] = Field(max_length=8)


class QuestionScopeReview(Contract):
    decisions: list[ScopeDecision] = Field(min_length=1)


def scoped_plan(plan, review, taken=()):
    """The plan with the review's splits. ``taken`` are task ids outside this plan that a part may not get either: the
    sub-questions a run took over from the one it extends (research_extension)."""
    if Counter(d.task_id for d in review.decisions) != Counter(t.id for t in plan.tasks):
        raise AppError("Die Umfangsprüfung muss jede Recherchefrage genau einmal prüfen.",
                       code="invalid_question_scope", status="blocked")
    decisions = {d.task_id: d for d in review.decisions}
    # Reserve even parents that will be replaced: a child must never acquire an
    # existing task's identity. Allocate in sorted order for order-independent IDs.
    reserved = {t.id for t in plan.tasks} | set(taken)
    child_ids = {}
    for task in sorted(plan.tasks, key=lambda t: t.id):
        for n, _ in enumerate(decisions[task.id].parts):
            identifier = f"{task.id}_{chr(97 + n)}"
            salt = 0
            while len(identifier) > 32 or identifier in reserved:
                identifier = f"{task.id[:17]}_{digest([task.id, n, salt])[:14]}"
                salt += 1
            child_ids[task.id, n] = identifier
            reserved.add(identifier)
    tasks, groups = [], {}
    for task in plan.tasks:
        parts = decisions[task.id].parts
        if not parts:
            tasks.append(task)
            continue
        indices = {i for part in parts for i in part.criterion_indices}
        if len(parts) < 2 or indices != set(range(len(task.acceptance))):
            raise AppError("Eine Aufteilung muss alle bisherigen Abschlusskriterien erhalten.",
                           code="invalid_question_scope", status="blocked")
        children = []
        for n, part in enumerate(parts):
            child_id = child_ids[task.id, n]
            child = QuestionTask.model_validate({**task.model_dump(), "id": child_id,
                **part.model_dump(exclude={"criterion_indices"})})
            tasks.append(child)
            children.append(child.id)
        groups[task.id] = children
    if len({t.id for t in tasks}) != len(tasks):
        raise AppError("Die Aufteilung erzeugt doppelte Fragen-IDs.", code="invalid_question_scope", status="blocked")
    for task in tasks:
        task.depends_on = list(dict.fromkeys(child for parent in task.depends_on for child in groups.get(parent, [parent])))
    from .question_dependencies import ordered_tasks
    ordered_tasks(tasks)
    return QuestionPlan(tasks=tasks), groups


def pending_task():
    return {"status": "pending", "step": 0, "read_refs": [], "current_refs": [], "catalog": [],
            "actions": [], "candidate_refs": [], "no_progress": 0, "fallbacks": 0, "web_attempts": 0,
            "pending": None, "answer": None, "draft_answer": None, "feedback": [], "reopenings": [],
            "activity": "Noch nicht bearbeitet", "reason": ""}
