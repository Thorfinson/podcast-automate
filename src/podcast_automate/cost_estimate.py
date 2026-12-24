"""What a billed run costs per model call, and the money view of its budget (D-146).

A run billed to the user's key (``claude_api``, OpenRouter) or one whose web search is billed needs a money limit.
Before and during such a run the Studio shows what it spent and what the rest is expected to cost: expected calls
(question_budget, script_budget) times the money one call costs. That figure comes from, in this order, the run's own
billed calls once there are enough of them, the project's last completed run of the same kind with the same model
(subscription runs count too: Claude Code reports the same calls' value at API prices), the table below, and for a
model the table does not know a high assumption (assumed_usd).
"""
from __future__ import annotations

import json
from datetime import date
from functools import lru_cache
from pathlib import Path

from .storage import read_text

# Mean Claude Code ``total_cost_usd`` per call (API prices) over the completed runs created 2026-09-26 to 2026-10-04:
# research 3,042 Sonnet 5.5 and 1,439 Opus 5.5 calls, script 1,071 and 735 (medians 0.30, 0.60, 0.85 and 1.18).
COST_TABLE_MEASURED_ON = date(2026, 10, 7)
DEFAULT_USD_PER_CALL = {
    ("research", "claude-sonnet-5-5"): 0.37, ("research", "claude-opus-5-5"): 0.75,
    ("script", "claude-sonnet-5-5"): 0.83, ("script", "claude-opus-5-5"): 1.17,
}
# A story agent's session (story_agent.run_agent) is one billed call that costs many times an ordinary one, so it has
# its own figure and stays out of every mean per call: the mean ``total_cost_usd`` of the 70 sessions on disk on
# 2026-12-23 (lowest 10.1, lowest tenth 16.2, median 23.1, highest 37.3). Before, a killed session was counted at the
# mean of the run's small calls, 0.05 USD with Haiku, and each stop and resume bought another one past the money limit.
SESSION_USD = 23.5
# No session starts with less money left than this: nine of ten sessions needed more.
SESSION_FLOOR_USD = 16.0
# The prompt versions of a session's rows and receipts from before they carried ``session``.
SESSION_PROMPT = "story_agent."
# OpenRouter names the same models in its own namespace.
MODEL_ALIASES = {"anthropic/claude-sonnet-5.5": "claude-sonnet-5-5", "anthropic/claude-opus-5.5": "claude-opus-5-5",
                 "anthropic/claude-sonnet-5.6": "claude-sonnet-5-6", "anthropic/claude-opus-5.6": "claude-opus-5-6"}
# A run's own mean decides once this many of its calls were priced.
MIN_PRICED_CALLS = 10


def canonical(model):
    return MODEL_ALIASES.get(model, model)


def table_usd(kind, model):
    """The measured money per call of a run kind and model, or None for a model the table does not know."""
    return DEFAULT_USD_PER_CALL.get((kind, canonical(model)))


# Models the table does not know, valued at a measured model. Haiku 5.5's tokens cost a twentieth of Sonnet 5.5's (CLI
# 2.1.293's catalog, D-166), so Sonnet 5.5's measured value per call bounds it from above unless a Haiku call used
# twenty times the tokens; no Haiku run had been priced when this was written (2026-11-15). Sonnet 5.6 and Opus 5.6
# cost per token what the 5.5 models do (2026-12-24), so those stand for them until a run has measured them: an
# estimate, no bound, since how many tokens they use is not known yet.
BOUNDED_BY = {"claude-haiku-5-5": "claude-sonnet-5-5", "claude-sonnet-5-6": "claude-sonnet-5-5",
              "claude-opus-5-6": "claude-opus-5-5"}


def assumed_usd(kind, model):
    """The money per call assumed for a billable model without a measurement: the value of the model it is valued at
    (BOUNDED_BY), else the highest measured value of the run kind (Opus 5.5's), a high estimate for Opus 5 and the
    OpenRouter models other than Claude's. Never None and never 0 (review 2026-11-14: such models counted at 0 USD).
    ``kind=None`` takes the highest value of every kind."""
    bound = BOUNDED_BY.get(canonical(model))
    rows = [(row_kind, usd) for (row_kind, name), usd in DEFAULT_USD_PER_CALL.items() if bound in (None, name)]
    return max([usd for row_kind, usd in rows if row_kind == kind] or [usd for _, usd in rows])


def fallback_usd(model):
    """The money an attempt without a reported cost is counted at when its run has no priced call yet: the higher
    measured value of the model, else the value assumed for it (assumed_usd)."""
    values = [usd for (_, name), usd in DEFAULT_USD_PER_CALL.items() if name == canonical(model)]
    return max(values) if values else assumed_usd(None, model)


def is_session(record):
    """Whether a billing row or a call receipt is a story agent's session."""
    return record.get("session") is True or str(record.get("prompt_version") or "").startswith(SESSION_PROMPT)


def session_usd(row):
    """The money a session without a reported cost is counted at: SESSION_USD, at most the cap it was given."""
    cap = row.get("cap_usd")
    known = isinstance(cap, (int, float)) and not isinstance(cap, bool) and cap > 0
    return min(SESSION_USD, cap) if known else SESSION_USD


def call_usd(metadata):
    """The money a call's receipt names: the billed amount, else Claude Code's value of a subscription call."""
    for key in ("separately_billed_cost", "reported_cost_usd"):
        value = metadata.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
            return float(value)
    return None


@lru_cache(maxsize=64)
def _run_mean(work: str, model: str):
    """Mean money per answered call of one finished run with this model, its story sessions left out; read once per
    process, since a completed run's calls no longer change."""
    total, count = 0.0, 0
    for path in Path(work).glob("calls/call_*/metadata.json"):
        try:
            metadata = json.loads(read_text(path))
        except (OSError, ValueError):
            continue
        if is_session(metadata) or canonical(metadata.get("requested_model")) != model:
            continue
        usd = call_usd(metadata)
        if usd is not None:
            total, count = total + usd, count + 1
    return (total / count, count) if count >= MIN_PRICED_CALLS else None


def project_mean(root: Path, kind, model, *, exclude=None):
    """The mean of the project's most recent completed run of this kind with this model, or None."""
    from .errors import AppError
    from .storage import read_yaml
    model = canonical(model)
    runs = sorted((root / "runs").glob("run_*"), reverse=True)
    for work in runs:
        if exclude is not None and work.name == exclude:
            continue
        try:
            manifest = read_yaml(work / "run_manifest.yaml") or {}
        except (OSError, ValueError, AppError):
            # read_yaml names a missing or unreadable manifest as invalid_project: such a folder is no completed run.
            continue
        if manifest.get("kind") != kind or manifest.get("status") != "completed":
            continue
        found = _run_mean(str(work), model)
        if found is not None:
            return found[0]
    return None


def per_call_usd(root: Path, work: Path, kind, model, budget=None):
    """Money one more call of this run is expected to cost, and where the figure comes from:
    ``run`` (its own billed calls), ``project`` (the last completed run), ``table`` (a measured value) or ``assumed``
    (a model nobody measured, assumed_usd).

    The run's mean counts its model attempts only (``model_billed_usd``, research.add_money): its Perplexity requests
    are money too, but no call. A budget settled before that field holds ``billed_usd`` alone."""
    budget = budget or {}
    priced = budget.get("priced_attempts", 0)
    if priced >= MIN_PRICED_CALLS:
        return budget.get("model_billed_usd", budget.get("billed_usd", 0.0)) / priced, "run"
    found = project_mean(root, kind, model, exclude=work.name)
    if found is not None:
        return found, "project"
    usd = table_usd(kind, model)
    return (usd, "table") if usd is not None else (assumed_usd(kind, model), "assumed")


def spent_usd(budget):
    """Money a run has spent: billed calls, the counted value of calls without a reported cost, and money spent
    outside its model calls (the Jev gap probe)."""
    return round(budget.get("billed_usd", 0.0) + budget.get("estimated_usd", 0.0) + budget.get("external_usd", 0.0), 4)


def cost_view(root: Path, work: Path, kind, model, limit, expected_calls, budget=None, sessions=0):
    """The money block of a billed run's projection; deterministic, so a resume rewrites it unchanged. ``sessions`` are
    the story sessions still expected beside ``expected_calls``, billed at their own figure (SESSION_USD)."""
    budget = budget or {}
    usd, source = per_call_usd(root, work, kind, model, budget)
    spent = spent_usd(budget)
    expected = round(usd * max(0, expected_calls) + SESSION_USD * max(0, sessions), 2) if usd is not None else None
    return {"limit_usd": limit, "spent_usd": spent, "per_call_usd": round(usd, 4) if usd is not None else None,
            "per_call_source": source, "expected_remaining_usd": expected,
            "expected_total_usd": round(spent + expected, 2) if expected is not None else None,
            "unpriced_attempts": budget.get("unpriced_attempts", 0),
            **({"sessions": sessions, "per_session_usd": SESSION_USD} if sessions > 0 else {}),
            "feasible": limit is None or expected is None or spent + expected <= limit,
            "table_measured_on": COST_TABLE_MEASURED_ON.isoformat()}


def money_view(root, work: Path, kind, limits, expected_calls, sessions=0):
    """The money block of a run's projection, or None for a run no key pays for (its projection stays as it was).
    ``sessions``, the story sessions still expected, cost money only on the Anthropic key; on OpenRouter they run on the
    subscription."""
    from .run_budget import run_text_generation
    from .storage import read_optional_json
    from .text_settings import BILLED_TEXT_PROVIDERS
    try:
        selection = run_text_generation(work) or {}
    except (ValueError, OSError):
        # A run folder without a readable request or manifest has no billed selection to show.
        return None
    if selection.get("provider") not in BILLED_TEXT_PROVIDERS:
        return None
    budget = read_optional_json(work / "budget.json", {}) or {}
    return cost_view(Path(root) if root is not None else work.parent.parent, work, kind, selection.get("model"),
                     getattr(limits, "cost_usd", None), expected_calls, budget,
                     sessions if selection.get("provider") == "claude_api" else 0)

