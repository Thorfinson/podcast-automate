"""Publish reviewed script artifacts separately from generation and review orchestration."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from functools import lru_cache

from .content_text import text as wording, transparency_lines
from .errors import AppError
from .models import EpisodeScript, host_labels
from .cast import POLISH_VERSION, host_roles
from .research_gap_probe import statuses
from .research_models import SourceIndex
from .script_advisories import advisories, established_terms
from .script_models import KnowledgeModel
from .sources import cited_documents
from .storage import atomic_text, file_hash, inside, outlast_sharing_violation, read_text, read_yaml, write_json, write_yaml
from .teaching import TEACHING_VERSION


# Measured on the German Transformer recordings of 2026-10-02: 125 to 131 words per minute, pauses included. The rate of
# every script run started before 2026-11-01; a run since takes its project's speaking rate (scripting.speaking_rate).
SPOKEN_WORDS_PER_MINUTE = 130


def script_metrics(script: EpisodeScript, rate: float = SPOKEN_WORDS_PER_MINUTE) -> dict:
    words = sum(len(re.findall(r"\b[\w’-]+\b", s.text)) for s in script.segments)
    pauses = sum(s.pause_after_ms for s in script.segments) / 60_000
    return {"words": words, "segments": len(script.segments),
            "estimated_minutes": round(words / rate + pauses, 2),
            "conservative_minutes": round(words / 100 + pauses, 2),
            "duration_basis": f"{rate:g} words/minute; conservative estimate 100; planned pauses included; "
                              "not measured audio"}


# The keys scripting.run_inputs writes last into a script run's inputs.json, in this order, and how much of the file's
# end holds them (late_input).
LATE_INPUTS = ("series_review_version", "speaking_rate", "episode_minutes")
INPUTS_TAIL = 8192


@lru_cache(maxsize=512)
def _late_inputs(path: str, modified: int, size: int) -> dict | None:
    """The LATE_INPUTS in the file as it was at ``modified``, read from its last lines; None where these lines are not
    the end of an inputs.json as run_inputs and storage.write_json write it, and the whole file has to be read."""
    with open(path, "rb") as stream:
        stream.seek(max(0, size - INPUTS_TAIL))
        lines = stream.read().decode("utf-8", errors="replace").splitlines()
    if not lines or lines.pop() != "}":
        return None
    found = {}
    # Written with an indent of two, only a key of the object itself starts a line this way, whatever a text holds.
    while lines and (match := re.fullmatch(r'  "(\w+)": (.*?),?', lines.pop())):
        if match[1] not in LATE_INPUTS:
            break
        found[match[1]] = json.loads(match[2])
        if match[1] == LATE_INPUTS[0]:
            # Everything before it is another key, so what was not met is not there.
            return found
    return None


def late_input(work, name):
    """One of the LATE_INPUTS of the script run in ``work``, or None. A finished run's inputs.json holds up to 112 MB of
    sources; the Studio's first overview read one per published episode, 16 seconds of it (2026-12-23 review)."""
    path = work / "inputs.json"
    try:
        state = path.stat()
        found = _late_inputs(str(path), state.st_mtime_ns, state.st_size)
        return (found if found is not None else json.loads(read_text(path))).get(name)
    except (OSError, ValueError, AttributeError):
        return None


def run_rate(work) -> float:
    """The words a minute a script run's lengths and estimates use: its inputs' ``speaking_rate`` (a run started since
    2026-11-01), else SPOKEN_WORDS_PER_MINUTE, which every earlier run was written and checked against."""
    rate = late_input(work, "speaking_rate")
    return rate if isinstance(rate, (int, float)) and not isinstance(rate, bool) and rate > 0 else SPOKEN_WORDS_PER_MINUTE


def titled_sources(sources: SourceIndex, titles: dict) -> SourceIndex:
    """``sources`` with the titles, authors and dates a run froze in its inputs (``source_titles``, by source id)."""
    if not titles:
        return sources
    return sources.model_copy(update={"sources": [
        source.model_copy(update=titles[source.id]) if source.id in titles else source for source in sources.sources]})


def run_sources(work, inputs: dict) -> SourceIndex:
    """The sources a script run started with, from its ``inputs`` (inputs.json). A run started since 2026-12-23 names the
    research run's own source index by path and checksum (scripting.run_inputs); an earlier one holds a copy."""
    if "sources" in inputs:
        return SourceIndex.model_validate(inputs["sources"])
    path = inside(work.parents[1], inputs["sources_file"]["path"])
    if not path.is_file() or file_hash(path) != inputs["sources_file"]["sha256"]:
        raise AppError("Das Quellenverzeichnis der Recherche, mit dem dieser Skriptlauf arbeitete, fehlt oder wurde "
                       "geändert.", code="invalid_research", status="blocked")
    return titled_sources(SourceIndex.model_validate_json(read_text(path)), inputs.get("source_titles") or {})


def episode_continuity(work, entry):
    """The prerequisite rows the teaching stage recorded; absent on very old work folders."""
    try:
        return json.loads((work / "teaching" / entry.episode_id / "continuity.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def story_report(folder):
    """What the episode's story agent did, for the quality report: its critiques' scores, the corpus sections it
    used beyond the material and the session's turns, duration and cost by the CLI's count (D-181)."""
    def read(path, default):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default
    session = read(folder / "session.json", {})
    # The best-rated draft the run took instead of the session's last one (story_agent.accepted_draft).
    taken = read(folder / "accepted_draft.json", {})
    critiques = [read(path, {}) for path in sorted((folder / "requests").glob("critique_*.answer.json"))]
    return {"critiques": [{key: value["score"] for key, value in answer["scores"].items()}
                          for answer in critiques if "scores" in answer],
            "corpus_sections": [row.get("reference") for row in read(folder / "sources_used.json", [])],
            "chapters_replanned": (folder / "outline.json").is_file(),
            "num_turns": session.get("num_turns"), "duration_ms": session.get("duration_ms"),
            "reported_cost_usd": session.get("total_cost_usd"),
            **({"draft_of_critique": taken["critique"]} if taken.get("critique") else {})}


def retained_episode_reports(root, previous, current):
    """Report entries of earlier runs whose published text is still the one they judged.

    A run that publishes one episode must not erase what the reviews said about the others:
    the caveats and advisories under ``episodes.<ep>`` belong to the text in
    ``episodes/<ep>/script.yaml`` for as long as that text is on disk. An entry is kept when
    its ``script_sha256`` still matches that file and dropped otherwise. Every kept entry names
    the run that produced it; entries written before the tag existed inherit the report's run.
    """
    if not isinstance(previous, dict) or not isinstance(previous.get("episodes"), dict):
        return {}
    kept = {}
    for episode_id, entry in previous["episodes"].items():
        if episode_id in current or not isinstance(entry, dict) or not isinstance(episode_id, str):
            continue
        if not re.fullmatch(r"ep_[a-z0-9_]+", episode_id):
            continue
        script = root / "episodes" / episode_id / "script.yaml"
        if not script.is_file() or entry.get("script_sha256") != file_hash(script):
            continue
        kept[episode_id] = {**entry, "run_id": entry.get("run_id") or previous.get("run_id")}
    return kept


def unowned_gap_probes(work):
    """Probe rows with hits only in sources no episode uses; reported, never routed or blocking."""
    path = work / "gap_probes.json"
    try:
        rows = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
    except (OSError, ValueError):
        return []
    return statuses([row for row in rows if isinstance(row, dict) and row.get("status") == "hits_unowned"])


def render_script(script, labels):
    """Speaker labels are host names or the role, never the voice preset that will read it."""
    lines = [f"# {script.title}", ""]
    for chapter in script.chapters:
        lines.extend([f"## {chapter.title}", ""])
        for segment in script.segments:
            if segment.chapter_id == chapter.chapter_id:
                # An older episode may speak a third host the brief no longer has.
                lines.extend([f"**{labels.get(segment.speaker_id, segment.speaker_id)}:** {segment.text}", ""])
    return "\n".join(lines)


def render_series_outline(plan, entries, *, language):
    """research/series_outline.md: the plan's episodes and which of them this run checked, in the podcast's language
    (D-153)."""
    overview = [f"# {wording(language, 'outline_title')}", "", plan.explanation_path, "", plan.scope_note, ""]
    for entry in plan.episodes:
        overview.extend([f"## {entry.episode_id}: {entry.title}", "", entry.central_question, "",
                         wording(language, "outline_planned", minutes=entry.target_minutes) +
                         wording(language, "outline_checked" if entry in entries else "outline_only_planned"), ""])
    return "\n".join(overview)


def episode_source_ids(script, entry, dossier) -> list[str]:
    """The sources an episode's show notes list: those its core and supporting findings rest on, which a plan without
    supporting ones lists as before, and those of the corpus sections a story agent's segments cite (D-182)."""
    listed = {*entry.finding_ids, *entry.supporting_finding_ids}
    return sorted({e.reference.split("#")[0] for f in dossier.findings if f.id in listed for e in f.evidence} |
                  {ref.split("#")[0] for segment in script.segments for ref in segment.source_refs})


def render_show_notes(script, entry, dossier, source_map, *, research_id, run_id, language):
    """The script run's show_notes.md: chapters, open deep dives and the sources of the episode's findings, in the
    podcast's language (D-153), ending with the transparency note (D-154)."""
    notes = [f"# {wording(language, 'notes_title', title=script.title)}", "", entry.central_question, "",
             f"## {wording(language, 'notes_chapters')}", "", *[f"- {c.title}" for c in script.chapters], "",
             f"## {wording(language, 'notes_limits')}", "", *[f"- {q}" for q in entry.deferred_questions], "",
             f"## {wording(language, 'notes_sources')}", ""]
    # Two URLs of the same work are one source for a listener; the assessment's work_id
    # says which those are, and a normalised title covers the sources without one.
    works = {a.source_id: a.work_id for a in dossier.source_assessments if a.work_id}
    listed = set()
    for source_id in episode_source_ids(script, entry, dossier):
        source = source_map.get(source_id)
        if source is None:
            # Only a cited corpus section could name a source outside the run's index, and ScriptRun.script_errors
            # refuses that before publishing; a listener's notes are not worth a crash over it.
            continue
        identity = works.get(source_id) or re.sub(r"\W+", " ", source.title).strip().casefold()
        if identity in listed:
            continue
        listed.add(identity)
        url = source.final_url or "../../" + source.raw_path
        notes.append(f"- [{source.title.replace('[', '').replace(']', '')}]({url})")
    notes.extend(["", f"## {wording(language, 'notes_traceability')}", "",
                  wording(language, "notes_runs", research=research_id, script=run_id),
                  wording(language, "notes_references"), "", *transparency_lines(language)])
    return "\n".join(notes)


def archive_other_series(root, plan, run_id):
    """Move the episode folders of another outline to ``episodes/archive/<time>_<run>/``; nothing is deleted. A
    folder belongs to this outline when its ``episode_plan.yaml`` is the plan's entry of the same id but for its
    scenes and its length, as for every run of one outline (a resume, a revision, one episode at a time): a story
    agent publishes its own chapters (D-181), and until 2026-11-03 each episode run of Asimov v2 archived the one before
    for them; a revision (D-191) and a new episode (D-192) may have their own minutes, and on 2026-11-08 publishing Geld
    S1's revised ep_002 (36 of 48 minutes) archived the revised ep_003 (38 of 58) for them. The recordings stay under
    ``exports/<ep>/<audio run>/``, where the archived ``audio_latest.json`` still finds them. Before (the user's
    choice, 2026-10-02), a new outline's scripts were published beside the old series, and old episodes the new plan
    lacks stayed in the Studio."""
    planned = {entry.episode_id: entry for entry in plan.episodes}
    stale = []
    for folder in sorted((root / "episodes").glob("ep_*")):
        if not folder.is_dir():
            continue
        entry, path = planned.get(folder.name), folder / "episode_plan.yaml"
        try:
            published = type(entry).model_validate(read_yaml(path)) if entry is not None and path.is_file() else None
        except (OSError, ValueError):
            published = None
        same = published is not None and published == entry.model_copy(
            update={"scenes": published.scenes, "target_minutes": published.target_minutes})
        if not same:
            stale.append(folder)
    if not stale:
        return None
    stamp = datetime.now(timezone.utc)
    destination = root / "episodes" / "archive" / f"{stamp.strftime('%Y%m%d_%H%M%S')}_{run_id}"
    destination.mkdir(parents=True, exist_ok=True)
    write_json(destination / "receipt.json", {"run_id": run_id, "archived_at": stamp.isoformat(),
                                              "episodes": [folder.name for folder in stale],
                                              "reason": "Folgen eines anderen Inhaltsverzeichnisses"})
    for folder in stale:
        try:
            outlast_sharing_violation(lambda folder=folder: folder.replace(destination / folder.name))
        except OSError as exc:
            raise AppError(f"Die frühere Folge {folder.name} lässt sich nicht ins Archiv verschieben, vermutlich ist eine "
                           "Datei darin geöffnet (etwa eine laufende Vertonung). Diese abschließen und fortsetzen.",
                           code="episodes_locked", status="blocked") from exc
    return destination


def publish_scripts(root, work, *, plan, entries, dossier, sources, config,
                    research_id, manifest, input_hash, text_generation, series_report):
    archive_other_series(root, plan, manifest.run_id)
    knowledge = KnowledgeModel.model_validate_json((work / "knowledge_model.json").read_text(encoding="utf-8"))
    knowledge.claims = dossier.findings
    outputs, episode_reports = [], {}
    for name, data in {"models/knowledge_model.yaml": knowledge.model_dump(),
                       "models/series_plan.yaml": plan.model_dump()}.items():
        write_yaml(root / name, data)
        outputs.append(root / name)
    atomic_text(root / "research/series_outline.md", render_series_outline(plan, entries, language=config.language))
    outputs.append(root / "research/series_outline.md")
    # A cited corpus section may come from the research's starting library (story_agent.corpus_documents, 2026-11-08).
    from .story_agent import corpus_documents
    documents = {s.id: s for s in corpus_documents(root, research_id, sources.sources)}
    for entry in entries:
        script = EpisodeScript.model_validate_json((work / "reviewed" / f"{entry.episode_id}.json").read_text(encoding="utf-8"))
        # Named as a reader should see them, also for a source an earlier parser stored (sources.cited_documents).
        source_map = {s.id: s for s in cited_documents(root, [
            documents[key] for key in episode_source_ids(script, entry, dossier) if key in documents])}
        folder = root / "episodes" / entry.episode_id
        write_yaml(folder / "episode_plan.yaml", entry.model_dump())
        write_yaml(folder / "script.yaml", script.model_dump())
        write_json(folder / "latest.json", {"run_id": manifest.run_id, "episode_ids": [entry.episode_id]})
        atomic_text(folder / "script.md", render_script(script, host_labels(config)))
        # The story agent's own plan (D-181); an episode written before D-184 published its teaching plan instead. A
        # revision's session could finish without one until check.py asked for it (2026-11-14 review: publish then
        # stopped on every resume): such an episode is published without a plan, and the plan of the text it replaces
        # goes, since it plans another text.
        story = work / "story" / entry.episode_id
        plan_file = story / "plan.md"
        if plan_file.is_file():
            atomic_text(folder / "story_plan.md", plan_file.read_text(encoding="utf-8"))
        else:
            (folder / "story_plan.md").unlink(missing_ok=True)
        atomic_text(folder / "show_notes.md", render_show_notes(script, entry, dossier, source_map,
                                                                research_id=research_id, run_id=manifest.run_id,
                                                                language=config.language))
        metrics = script_metrics(script, run_rate(work))
        teaching_report = json.loads((work / "reviews" / f"{entry.episode_id}_teaching.json").read_text(encoding="utf-8"))
        # ``reviews/<ep>.json`` is the review of exactly this text: a series repair rewrites both.
        episode_reports[entry.episode_id] = {**metrics, "script_sha256": file_hash(folder / "script.yaml"),
            "run_id": manifest.run_id,
            "structure_check": "passed", "model_review": json.loads((work / "reviews" / f"{entry.episode_id}.json").read_text(encoding="utf-8")),
            "teaching_review": teaching_report, "story_agent": story_report(story),
            "dismissed_gaps": teaching_report.get("dismissed_gaps", []),
            "advisories": advisories(script, entry, metrics, language=config.language,
                                     terms=established_terms(episode_continuity(work, entry)))}
        outputs.extend(folder / name for name in ("episode_plan.yaml", "story_plan.md", "script.yaml", "script.md",
                                                  "show_notes.md", "latest.json") if (folder / name).is_file())
    quality_path = root / "reports/script_quality.yaml"
    previous = read_yaml(quality_path) if quality_path.is_file() else {}
    # The top-level ``run_id`` is this run; each episode entry names the run that judged its text.
    episodes = {**retained_episode_reports(root, previous, set(episode_reports)), **episode_reports}
    report = {"schema_version": "1.0", "run_id": manifest.run_id, "research_run_id": research_id,
              "status": "script_checks_passed", "input_hash": input_hash, "episodes": episodes,
              "planned_episodes": [e.episode_id for e in plan.episodes], "human_reviewed": False,
              "all_planned_scripts_checked": len(entries) == len(plan.episodes),
              "complete_series_review": bool(series_report and series_report["status"] == "passed"),
              "series_review": series_report, "audio_generated": False,
              "gap_probes_unowned": unowned_gap_probes(work),
              "budget": json.loads((work / "budget.json").read_text()),
              "model_notes": "A model review can miss errors; durations are estimates until audio is measured."}
    report["teaching_version"] = TEACHING_VERSION
    report["text_generation"] = text_generation
    report["host_roles"] = host_roles(config)
    report["polish_version"] = POLISH_VERSION
    report["foundation_research"] = [p.relative_to(root).as_posix()
        for p in sorted((work / "teaching").glob("ep_*/supplement*/receipt.json"))]
    write_yaml(quality_path, report)
    write_json(root / "episodes/latest.json", {"run_id": manifest.run_id, "episode_ids": list(episode_reports)})
    write_yaml(root / "episodes/audio_review.yaml", {
        "script_run_id": manifest.run_id, "status": "awaiting_user_script_review", "audio_approved": False,
        "scripts": {key: value["script_sha256"] for key, value in episode_reports.items()},
        "instruction": "Nutzer liest zuerst den aktuellen Skriptstand. Audio erst nach ausdrücklichem Auftrag erzeugen."})
    # Audio review is a mutable decision about this script hash, not an immutable script output.
    outputs.extend([root / "reports/script_quality.yaml", root / "episodes/latest.json"])
    write_json(work / "published_artifacts.json", {str(p.relative_to(root)): file_hash(p) for p in outputs})
    return [*outputs, work / "published_artifacts.json"]

