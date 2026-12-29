"""Render an approved, reviewed episode with resumable chapter batches."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path

from .audio import PAUSE_TAGS, assemble, run_tts, worker_path
from .content_text import DEFAULT as DEFAULT_LANGUAGE, text as wording, transparency_lines
from .errors import AppError
from .expression import ALLOWED_TAGS, BACKCHANNELS, EXPRESSION_VERSION, plan_expression, untagged
from .elevenlabs_speech import (ELEVENLABS_SPEECH_VERSION, PASSAGE_RULE as ELEVENLABS_PASSAGE_RULE,
                                REQUEST_CHARACTERS as ELEVENLABS_REQUEST_CHARACTERS, check_elevenlabs_rows,
                                passage_turns as elevenlabs_turns, plan as elevenlabs_plan, run_elevenlabs_tts)
from .google_speech import (GOOGLE_SPEECH_VERSION, check_google_rows, heard_texts, passage_rule, passage_units,
                            run_google_tts)
from .models import THIRD_HOST, TWO_HOSTS, EpisodeScript, ResearchLimits, RunManifest, StageRecord, host_labels, host_roles_of
from .music import credit_line, montage_music, music_hash, music_record
from .provider_pool import AdapterPool
from .research import refund_call, reserve_call, settle_call, unanswered
from .research_patches import MAX_REJECTIONS
from .run_budget import run_text_generation
from .qwen_worker import spoken_settings
from .runner import execute_stages, manifest_path, outputs_valid
from .script_artifacts import run_rate
from .script_models import SeriesPlan
from .series_review import load_series_review, require_passing_series, reviewed_scripts
from .script_checks import revision_floor
from .scripting import validate_script
from .speech import (AudioChoice, ELEVENLABS_PROVIDER, PASSAGE_PROVIDERS, SPEECH_VERSION, audio_generation_record,
                     check_gemini_rows, run_gemini_tts, same_audio_generation, selected_audio)
from .speech_takes import run_usage, takes_credits
from .spoken_forms import (SpokenForms, bound_overrides, fitting_overrides, load_forms, report as pronunciation_report,
                           spoken_text)
from .story_agent import story_entry
from .storage import (QWEN_SOUND_FIELDS, approves_brief, atomic_text, bound_brief, digest, file_hash, file_lock, inside,
                      load_project, project_hash, project_lock, read_optional_json, read_yaml, write_json, write_yaml)


def engine_hashes(path):
    """The hashes a recording may have bound for an engine file: its text with LF line ends first, which every
    recording binds since 2026-11-14 and which is the same in a Windows checkout (CRLF), a fresh clone and the wheel;
    then its bytes as they are and with CRLF line ends, which recordings bound before."""
    raw = Path(path).read_bytes()
    text = raw.replace(b"\r\n", b"\n")
    return list(dict.fromkeys(hashlib.sha256(form).hexdigest() for form in (text, raw, text.replace(b"\n", b"\r\n"))))


def research_intact(root, run_id):
    """Whether the research run a script run read is completed and its own files are as it finished them. A recording
    binds this research, not the project's newest one (the user's decision of 2026-11-14): new focus questions or a
    new research run leave the published episodes recordable. Its own files are those under its run id (its run
    folder and its sources); the copies it published for the project (research/latest.json, research/dossier.yaml and
    the like) are the newest research run's once another one has finished."""
    if not isinstance(run_id, str):
        return False
    try:
        manifest = RunManifest.model_validate(read_yaml(manifest_path(root, run_id)))
    except (AppError, ValueError):
        return False
    if (manifest.kind != "research" or manifest.status != "completed" or not manifest.stages
            or any(record.status != "completed" for record in manifest.stages.values())):
        return False
    own = {path: checksum for record in manifest.stages.values() for path, checksum in record.outputs.items()
           if run_id in Path(path).parts}
    try:
        return bool(own) and all(file_hash(inside(root, path)) == checksum for path, checksum in own.items())
    except (OSError, AppError):
        return False


# The characters a speech engine takes for markup in a spoken text: Gemini and ElevenLabs read <…> as a tag (ElevenLabs'
# words for Gemini's tags dropped an unknown one with every word inside: „<5 % und über >95 %“ lost „5 % und über“) and
# |…| as the other host's reaction. The engine hears words instead (spoken_symbols); the allowed tags stay tags.
SYMBOL_WORDS = {"de-DE": {"<=": "höchstens", ">=": "mindestens", "<": "weniger als", ">": "mehr als"},
                "en-US": {"<=": "at most", ">=": "at least", "<": "less than", ">": "more than"}}
ARROW_SIGNS = {"<->": "↔", "<=>": "⇔", "->": "→", "=>": "⇒", "<-": "←"}
SYMBOL = re.compile(r"<->|<=>|<=|>=|->|=>|<-|[<>|]")
KEPT_TAGS = re.compile("(" + "|".join(re.escape(tag) for tag in ALLOWED_TAGS) + ")")


def spoken_symbols(text, language):
    """``text`` with <, > and | spoken as words or signs that no engine takes for a tag or a reaction, except the
    expression layer's own tags (expression.ALLOWED_TAGS). A text without them is returned as it is."""
    if not re.search(r"[<>|]", text):
        return text
    words = SYMBOL_WORDS.get(language, SYMBOL_WORDS[DEFAULT_LANGUAGE])

    def say(match):
        sign = match.group(0)
        return " " + (ARROW_SIGNS.get(sign) or words.get(sign) or "") + " "
    parts = KEPT_TAGS.split(text)
    said = " ".join("".join(part if index % 2 else SYMBOL.sub(say, part) for index, part in enumerate(parts)).split())
    return re.sub(r"\s+([.,;:!?)])", r"\1", re.sub(r"\(\s+", "(", said))


def symbol_overrides(script, table, overrides, language):
    """The per-segment spoken forms a recording speaks: the operator's (``overrides``), and for every segment whose
    spoken text holds <, > or |, that text as spoken_symbols says it. The operator's own forms are what the decision,
    the inputs and the show notes keep; these go to the engines and the expression layer."""
    derived = {}
    for segment in script.segments:
        spoken = spoken_text(segment, table, overrides)
        said = spoken_symbols(spoken, language)
        if said != spoken:
            derived[segment.segment_id] = said
    return {**overrides, **derived} if derived else overrides


def reviewed_episode(root, config, episode):
    pointer = root / "episodes" / episode / "latest.json"
    per_episode = pointer.exists()
    latest = json.loads((pointer if per_episode else root / "episodes/latest.json").read_text(encoding="utf-8"))
    work = manifest_path(root, latest["run_id"]).parent
    manifest = RunManifest.model_validate(read_yaml(work / "run_manifest.yaml"))
    inputs = json.loads((work / "inputs.json").read_text(encoding="utf-8"))
    # A story agent's run writes in its story stage and has no polishing (D-181), although its inputs name the polish
    # version every script run records; until 2026-11-01 its episodes were refused here as unreviewed.
    story = "story" in manifest.stages
    required_stages = ["planning", "story" if story else "writing", "review"]
    if "teaching" in manifest.stages:
        required_stages.append("teaching")
    if "polishing" in manifest.stages or (inputs.get("polish_version") and not story):
        required_stages.append("polishing")
    if manifest.kind != "script" or manifest.status != "completed" or any(
        name not in manifest.stages or not outputs_valid(root, manifest.stages[name]) for name in required_stages
    ):
        raise AppError("Ein vollständig geprüftes Skript wird benötigt.", code="invalid_script", status="blocked")
    plan = SeriesPlan.model_validate_json((work / "series_plan.json").read_text(encoding="utf-8"))
    if inputs.get("series_review_version"):
        request = json.loads((work / "script_request.json").read_text(encoding="utf-8"))
        require_passing_series(load_series_review(work, plan, reviewed_scripts(work, plan, request.get("episode")),
                                                  manifest.input_hash))
    entry = next((e for e in plan.episodes if e.episode_id == episode), None)
    if entry is None or episode not in latest["episode_ids"]:
        raise AppError("Für diese Folge fehlt ein geprüftes Skript.", code="unknown_episode", status="blocked")
    # The agent's own chapters are what the script was checked against (story/<episode>/entry.json).
    entry = story_entry(work, entry) if story else entry
    folder = root / "episodes" / entry.episode_id
    required_outputs = [f"episodes/{episode}/script.yaml", f"episodes/{episode}/script.md",
                        f"episodes/{episode}/episode_plan.yaml"]
    if not per_episode:
        required_outputs.append("reports/script_quality.yaml")
    for relative in required_outputs:
        if file_hash(root / relative) != manifest.stages["publish"].outputs.get(relative):
            raise AppError("Skript oder Leseansicht geändert; zuerst den neuen Text prüfen.",
                           code="script_edited", status="blocked")
    script = EpisodeScript.model_validate(read_yaml(folder / "script.yaml"))
    reviewed = EpisodeScript.model_validate_json((work / "reviewed" / f"{episode}.json").read_text(encoding="utf-8"))
    # The script run's own research, completed and intact, not the project's newest (research_intact). Checked at the
    # words a minute the run wrote it at (script_artifacts.run_rate, D-184) and against the hosts it wrote for: a brief
    # that gained a third host since refused every recording of the episodes written before (D-288).
    hosts = tuple(inputs.get("host_roles") or TWO_HOSTS)
    if not research_intact(root, inputs.get("research_run")) or script != reviewed or validate_script(
            script, entry, roles=hosts, rate=run_rate(work),
            floor_words=revision_floor(inputs.get("revision"), episode)):
        raise AppError("Skript und geprüfte Recherche passen nicht zusammen.", code="invalid_script", status="blocked")
    if THIRD_HOST in hosts and THIRD_HOST not in host_roles_of(config):
        raise AppError("Diese Folge hat drei Hosts, das Projekt nur noch zwei. Den dritten Host wieder eintragen oder die "
                       "Folge überarbeiten.", code="third_host_missing", status="blocked")
    return manifest, script, file_hash(folder / "script.yaml")


def migrate_review_ownership(root, script_manifest):
    """Older script runs incorrectly hashed the mutable audio decision as a script output."""
    outputs = script_manifest.stages["publish"].outputs
    if "episodes/audio_review.yaml" not in outputs:
        return
    work = manifest_path(root, script_manifest.run_id).parent
    write_json(work / "audio_review_ownership_migration.json", {
        "reason": "Audio decisions change after script review; the script itself remains immutable.",
        "previous_publish_outputs": dict(outputs)})
    outputs.pop("episodes/audio_review.yaml")
    inventory = work / "published_artifacts.json"
    data = json.loads(inventory.read_text(encoding="utf-8"))
    data.pop("episodes/audio_review.yaml", None)
    data.pop("episodes\\audio_review.yaml", None)
    write_json(inventory, data)
    outputs[inventory.relative_to(root).as_posix()] = file_hash(inventory)
    write_yaml(work / "run_manifest.yaml", script_manifest.model_dump(mode="json"))


def select_script(script, segments, *, title=None, episode_id=None):
    chapters = {s.chapter_id for s in segments}
    return EpisodeScript(episode_id=episode_id or script.episode_id, title=title or script.title,
        purpose=script.purpose, chapters=[c for c in script.chapters if c.chapter_id in chapters],
        segments=segments)


def timestamp(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 3600:d}:{total % 3600 // 60:02d}:{total % 60:02d}" if total >= 3600 \
        else f"{total // 60:d}:{total % 60:02d}"


def episode_chapters(root, destination, parts):
    """Chapter titles with their timestamp inside their own part, as measured at assembly."""
    rows = []
    for part in parts["parts"]:
        folder = (root / part["audio"]).parent
        try:
            measured = json.loads((folder / "chapters.json").read_text(encoding="utf-8"))["chapters"]
        except (OSError, ValueError, KeyError):
            continue
        for chapter in measured:
            rows.append({"part": part["part"], "chapter_id": chapter["chapter_id"], "title": chapter["title"],
                         "start_seconds": chapter["start_seconds"], "timestamp": timestamp(chapter["start_seconds"])})
    return rows


def voices_line(voices, labels, language):
    if "host_c" in voices and "host_c" in labels:
        # A third host (D-179) is named with its voice; two hosts keep the line they always had.
        return wording(language, "export_voices_three", voice_a=voices["host_a"], host_a=labels["host_a"],
                       voice_b=voices["host_b"], host_b=labels["host_b"], voice_c=voices["host_c"],
                       host_c=labels["host_c"])
    return wording(language, "export_voices", voice_a=voices["host_a"], host_a=labels["host_a"],
                voice_b=voices["host_b"], host_b=labels["host_b"])


def render_export_notes(script, chapters, choice, overrides, labels=None, *, language, music=None):
    """Show notes the script stage cannot write: they need measured audio to carry timestamps. In the podcast's
    language (D-153), ending with the transparency note (D-154). A recording with music credits it as its license
    asks (D-189)."""
    labels = labels or host_labels(None)
    lines = [f"# {script.title}", "",
             (wording(language, "export_version_three", host_a=labels["host_a"], host_b=labels["host_b"],
                      host_c=labels["host_c"]) if "host_c" in labels and "host_c" in choice.voices else
              wording(language, "export_version", host_a=labels["host_a"], host_b=labels["host_b"])),
             voices_line(choice.voices, labels, language), *([credit_line(music, language)] if music else []), "",
             f"## {wording(language, 'export_chapters')}", ""]
    if chapters:
        lines.extend(f"- {row['timestamp']} {row['title']}"
                     + (wording(language, "export_part", part=row["part"]) if row["part"] > 1 else "") for row in chapters)
    else:
        lines.append(f"- {wording(language, 'export_untimed')}")
    if overrides:
        lines.extend(["", f"## {wording(language, 'export_pronunciation')}", "",
                      wording(language, "export_pronunciation_note"), ""])
        lines.extend(f"- `{sid}`: {spoken}" for sid, spoken in sorted(overrides.items()))
    lines.extend(["", wording(language, "export_measured"), "", *transparency_lines(language)])
    return "\n".join(lines)


def render_listening_sheet(script, chapters, *, language):
    """A sheet to fill in while listening; nothing here is filled in automatically. Each part's times start at 0:00,
    so an episode in several parts names the part of every row, as the show notes do. In the podcast's language
    (D-153), ending with the transparency note (D-154)."""
    rows = chapters or [{"timestamp": "0:00", "title": chapter.title} for chapter in script.chapters]
    parted = any(row.get("part", 1) > 1 for row in rows)
    columns = [wording(language, key) for key in ("sheet_time", "sheet_chapter", "sheet_unclear", "sheet_attention",
                                               "sheet_pronunciation")]
    lines = [f"# {wording(language, 'sheet_title', title=script.title)}", "", wording(language, "sheet_intro"), "",
             "| " + (f"{wording(language, 'sheet_part')} | " if parted else "") + " | ".join(columns) + " |",
             "| " + ("--- | " if parted else "") + "--- | --- | --- | --- | --- |"]
    lines.extend("| " + (f"{row.get('part', 1)} | " if parted else "") + f"{row['timestamp']} | {row['title']} | | | |"
                 for row in rows)
    lines.extend(["", wording(language, "sheet_done"), "", *transparency_lines(language)])
    return "\n".join(lines)


def render_export_readme(script, recordings, voices, labels, overrides, *, language):
    """The export's README.md: each recording as (path relative to the export, duration in seconds), the voices and
    any deviating spoken forms, in the podcast's language (D-153)."""
    lines = [f"# {script.title}", "", wording(language, "first_version"), voices_line(voices, labels, language), ""]
    lines.extend(f"- {wording(language, 'readme_listen', path=path, minutes=seconds / 60)}" for path, seconds in recordings)
    if overrides:
        lines.extend(["", f"## {wording(language, 'readme_spoken_forms')}", ""])
        lines.extend(f"- `{sid}`: {spoken}" for sid, spoken in sorted(overrides.items()))
    lines.extend(["", wording(language, "readme_complete"), wording(language, "readme_no_review"), ""])
    return "\n".join(lines)


def check_rows(root, script, report, config, *, table=None, overrides=None):
    rows = report.get("segments", [])
    table = table if table is not None else SpokenForms()
    if [row.get("segment_id") for row in rows] != [s.segment_id for s in script.segments]:
        raise AppError("TTS-Bericht passt nicht zum Skript.", code="invalid_audio")
    for row, segment in zip(rows, script.segments, strict=True):
        path = inside(root / "cache/audio", row["path"])
        settings = row.get("settings", {})
        # A row without a spoken form carries no spoken_text, exactly as rows did before spoken
        # forms existed; a row with one must carry the form the table produces today.
        expected = {"voice": config.voice_profile[segment.speaker_id], "text": segment.text,
                    "language": {"de-DE": "German", "en-US": "English"}[config.language],
                    "revision": config.runtime.tts_revision, "seed": config.runtime.seed,
                    "attention": config.runtime.tts_attention, "device": config.runtime.tts_device,
                    "model": config.runtime.tts_model, "spoken_text": None,
                    **spoken_settings(segment.text, spoken_text(segment, table, overrides))}
        if not path.is_file() or file_hash(path) != row.get("sha256") or any(
                settings.get(key) != value for key, value in expected.items()):
            raise AppError("Audio, Stimme oder Text stimmt nicht mit dem Auftrag überein.", code="invalid_audio")
    return [inside(root / "cache/audio", row["path"]) for row in rows]


def saved_approval(root, episode, script_hash, audio_generation, music=None):
    """Whether the stored audio decision already approves this script with this audio choice.

    The one rule for the pipeline and the Studio: the decision says ``audio_approved``, names
    this episode's current script hash, and was made for the same provider and voices
    (``same_audio_generation`` reads a decision without a pause policy as today's defaults)
    and the same music (music.py; a decision without music, none).
    A spoken form is not an editorial decision, so a re-render with a saved approval starts
    without asking again.
    """
    folder = root / "episodes" / episode
    decision_path = folder / "audio_review.yaml"
    if not decision_path.is_file():
        decision_path = root / "episodes/audio_review.yaml"
    if not decision_path.is_file():
        return False
    decision = read_yaml(decision_path)
    return (decision.get("audio_approved") is True
            and (decision.get("scripts") or {}).get(episode) == script_hash
            and same_audio_generation(decision.get("audio_generation"), audio_generation)
            and decision.get("music") == music)


def episode_spoken(root, episode, script, language=None):
    """What each segment of a published episode would be spoken as: the table and the episode's overrides applied,
    and with ``language`` the markup characters as a recording speaks them (symbol_overrides)."""
    folder = root / "episodes" / episode
    decision = read_yaml(folder / "audio_review.yaml") if (folder / "audio_review.yaml").is_file() else {}
    overrides, _ = fitting_overrides(decision, script, file_hash(folder / "script.yaml"))
    table = load_forms(root)
    if language is not None:
        overrides = symbol_overrides(script, table, overrides, language)
    return {s.segment_id: spoken_text(s, table, overrides) for s in script.segments}


def recording_unmarked(root, report):
    """Whether a recording's MP3 lacks the AI marking (D-154): an audio_report.json that does not say
    ``ai_marking_embedded: true``, as every recording made before 2026-10-07 has it. The Studio calls such a recording
    outdated, so it is assembled again from the cache (montage_only)."""
    for part in (report or {}).get("parts") or []:
        try:
            folder = inside(Path(root), part["audio"]).parent
        except (AppError, KeyError, TypeError):
            return True
        data = read_optional_json(folder / "audio_report.json", {})
        if not isinstance(data, dict) or data.get("ai_marking_embedded") is not True:
            return True
    return False


def steady_choice(choice, language):
    """``choice`` as ``language`` speaks it, without what the montage alone does with the takes (the tempo). The
    expression switch stays in, unlike in same_audio_generation: a remix speaks the tags of the recording it remixes,
    so a switch turned on would keep an episode without expression and one turned off would speak the old tags again
    (Codex review on #30)."""
    spoken = choice.for_language(language)
    data = spoken.model_copy(update={"pace": {key: pace.model_copy(update={"tempo": 1.0})
                                              for key, pace in spoken.pace.items()}}).model_dump()
    return AudioChoice.model_validate(data).model_dump()


def montage_only(root, report, choice, voices, music, language):
    """Whether this recording differs from the episode's latest one only in what the montage adds to the same takes:
    the music, the tempo or the AI marking (the Studio's „mit Musik neu zusammensetzen“ and a new tempo)."""
    stored = report.get("audio_generation")
    if report.get("voices") != voices or not isinstance(stored, dict):
        return False
    try:
        before = AudioChoice.model_validate(stored)
    except ValueError:
        return False
    if steady_choice(before, language) != steady_choice(choice, language):
        return False
    return (report.get("music") != music or recording_unmarked(root, report)
            or before.pace_for(language).tempo != choice.pace_for(language).tempo)


def recorded_tags(root, episode, script_hash, *, backchannels):
    """The episode's latest recording of this script: its report and the tags it spoke (``tags``, None where they were
    placed for the other kind of recording), and whether it ran the expression layer (``layer``); None without one."""
    report = read_optional_json(root / "episodes" / episode / "audio_latest.json", {})
    if (not isinstance(report, dict) or report.get("script_sha256") != script_hash
            or not isinstance(report.get("run_id"), str)):
        return None
    try:
        work = manifest_path(root, report["run_id"]).parent
    except AppError:
        return None
    saved = read_optional_json(work / "expression.json")
    tags = (saved["segments"] if isinstance(saved, dict) and saved.get("version") == EXPRESSION_VERSION
            and saved.get("script_sha256") == script_hash and isinstance(saved.get("segments"), dict)
            and bool(saved.get("backchannels")) == bool(backchannels) else None)
    return {"report": report, "run_id": report["run_id"], "tags": tags, "layer": saved is not None}


def elevenlabs_fit(script, heard, styles):
    """Refuse a recording a passage of which is longer than ElevenLabs takes in one request (the engine's own check,
    elevenlabs_speech.REQUEST_CHARACTERS), before anything is asked for: until 2026-11-14 such a passage stopped the
    recording only when its turn came, after the passages before it were paid for, and every resume stopped there."""
    for indices in elevenlabs_plan(script):
        segments = [script.segments[index] for index in indices]
        size = sum(len(text) for _, text in elevenlabs_turns(segments, heard, styles))
        if size > ELEVENLABS_REQUEST_CHARACTERS:
            span = segments[0].segment_id + (f" bis {segments[-1].segment_id}" if len(segments) > 1 else "")
            raise AppError(f"Abschnitt {span} ist mit {size} Zeichen länger als die {ELEVENLABS_REQUEST_CHARACTERS} "
                           "Zeichen, die ElevenLabs je Anfrage verträgt. Es wurde nichts angefragt; den Abschnitt oder "
                           "seine Sprechform kürzen.", code="invalid_speech", status="blocked",
                           details={"segment_ids": [segment.segment_id for segment in segments]})


def expression_invoke(pool, work, limits):
    """One text-model call of the expression layer, charged against ``work``'s own small allowance."""
    def invoke(prompt, schema, version):
        number = reserve_call(work, limits, billed=pool.billed())
        try:
            return pool.structured(prompt, schema, work / "calls" / f"call_{number:03d}", prompt_version=version)[0]
        except AppError as exc:
            if unanswered(exc):
                refund_call(work, number)
            raise
        except BaseException:
            refund_call(work, number)
            raise
        finally:
            # A billed text model's money counts against the project's money limit (D-146, D-148).
            settle_call(work, number)
    return invoke


def backchannels_for(choice, language):
    """The listener reactions a recording with ``choice`` can speak: only two-host passages (google_speech,
    elevenlabs_speech), where the other host is there to speak them."""
    return BACKCHANNELS[language] if choice.provider in PASSAGE_PROVIDERS else ()


def saved_expression(root, episode, script_hash, *, backchannels=False):
    """The tags placed for an episode's published script while it is read (tag_episode), if they still belong to it
    and were placed for the same kind of recording: with listener reactions or without (``backchannels``)."""
    path = root / "episodes" / episode / "expression.json"
    try:
        saved = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    except (OSError, ValueError):
        return None
    if (isinstance(saved, dict) and saved.get("version") == EXPRESSION_VERSION and saved.get("script_sha256") == script_hash
            and isinstance(saved.get("segments"), dict) and bool(saved.get("backchannels")) == bool(backchannels)):
        return saved
    return None


def reading_hash(root, episode, script_hash, *, backchannels=False):
    """The hash of the tags the reader saw for this recording, which an approval carries: expression.json's while it
    belongs to the current script and to this kind of recording (saved_expression), else none (""). A reading placed
    for another route or an earlier script counts as none, as the reading page shows it; the recording then places its
    own tags, unread, as the approval card says (2026-10-07: after the switch to Google every reading placed before
    refused the approval as „Ausdruck neu gesetzt“)."""
    path = root / "episodes" / episode / "expression.json"
    saved = saved_expression(root, episode, script_hash, backchannels=backchannels)
    return file_hash(path) if saved is not None and path.is_file() else ""


def tag_episode(root, episode, *, api_key=None):
    """Place the inline audio tags of one published episode, so the reader sees them before approving audio
    (the user's wish of 2026-09-29: the expression belongs in the script check). The text model of the episode's
    script run answers once, with at most two corrections, under a fresh allowance of its own in
    ``studio/expression/<episode>/<time>``. ``episodes/<episode>/expression.json`` binds the tags to the script
    hash and records the spoken text they were placed on; a Gemini recording speaks exactly these. For a Google
    recording they include the other host's reactions (backchannels_for)."""
    root = root.resolve()
    config = load_project(root)
    script_manifest, script, script_hash = reviewed_episode(root, config, episode)
    spoken = episode_spoken(root, episode, script, config.language)
    work = root / "studio" / "expression" / episode / datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    pool = AdapterPool(config.runtime, script_text_generation(root, config, script_manifest.run_id), api_key=api_key)
    limits = ResearchLimits(model_calls=MAX_REJECTIONS + 1, search_rounds=1, sources=1,
                            cost_usd=config.research_limits.cost_usd)
    reactions = backchannels_for(selected_audio(root, config), config.language)
    tags, rejected = plan_expression(expression_invoke(pool, work, limits), script, spoken,
                                     language=config.language, labels=host_labels(config), backchannels=reactions)
    record = {"version": EXPRESSION_VERSION, "script_sha256": script_hash, "segments": tags,
              "spoken": {key: spoken[key] for key in tags}, "placed_at": datetime.now(timezone.utc).isoformat(),
              **({"backchannels": True} if reactions else {}), **({"rejected": rejected} if rejected else {})}
    write_json(root / "episodes" / episode / "expression.json", record)
    return record


def script_text_generation(root, config, script_run_id):
    """The text model the episode's script run used, for the expression layer; the Codex default before runs saved one."""
    # A script run the user switched to another provider keeps that choice here too.
    current = run_text_generation(manifest_path(root, script_run_id).parent)
    return current or {"provider": "codex_cli", "model": config.runtime.codex_model, "reasoning_effort": None}


def run_episode_audio(root: Path, *, episode=None, approve_audio=False, approval_note="",
                      resume=False, run_id=None, expected_script_hash=None, expected_readable_hash=None,
                      expected_config_hash=None, audio_choice=None, api_key=None, expected_audio_hash=None,
                      parallel_remote=False, expected_expression_hash=None, speech_key=None, elevenlabs_key=None,
                      expected_music_hash=None, keep_recorded_tags=False):
    """``api_key`` is the OpenRouter key (OpenRouter speech, and the expression layer's text model when it is an
    OpenRouter one); ``speech_key`` is the Google key a Google recording speaks with, ``elevenlabs_key`` the
    ElevenLabs key an ElevenLabs recording speaks with. ``expected_music_hash`` is the music the approval named
    (music.music_hash). ``keep_recorded_tags`` is the bulk approval „mit Musik neu zusammensetzen“: nobody read the
    episode again, so a recording that differs only in the montage speaks what the last one spoke."""
    root = root.resolve()
    with project_lock(root, shared=parallel_remote), ExitStack() as locks:
        config = load_project(root)
        if resume:
            path = manifest_path(root, run_id)
            manifest = RunManifest.model_validate(read_yaml(path))
            request = json.loads((path.parent / "inputs.json").read_text(encoding="utf-8"))
            episode = request["episode_id"]
            saved_choice = request.get("audio_generation")
            keep_recorded_tags = request.get("keep_recorded_tags") is True
            if audio_choice is not None and not same_audio_generation(
                    saved_choice, AudioChoice.model_validate(audio_choice).for_language(config.language).model_dump()):
                raise AppError("Audioanbieter oder Stimmen geändert. Fortsetzen nutzt die gespeicherte Auswahl.", code="inputs_changed", status="blocked")
            audio_choice = saved_choice
        # The command line records with the brief's Qwen voices, a third host's own included (D-179).
        choice = (AudioChoice.model_validate(audio_choice) if audio_choice is not None else
                  AudioChoice(voices=config.voice_profile,
                              third_voice=config.third_host.voice if config.third_host else None))
        if parallel_remote and not choice.remote:
            raise AppError("Lokales Qwen wird einzeln ausgeführt.", code="invalid_parallel_audio", status="blocked")
        episode_folder = inside(root / "episodes", episode)
        locks.enter_context(file_lock(episode_folder / ".audio.lock"))

        def save_decision(decision):
            # Each episode owns its decision. The old series-level file is only
            # a compatibility pointer to the most recently updated decision.
            # Per-segment spoken forms are the operator's, not this run's, so they survive.
            previous = read_yaml(episode_folder / "audio_review.yaml") if (episode_folder / "audio_review.yaml").is_file() else {}
            # A new rendering invalidates an earlier listening review, so its note goes with it.
            carry = () if "human_listening_reviewed" in decision else ("human_listening_reviewed", "listening_note")
            # With the text each form was made for, before this decision names another script (spoken_forms).
            kept = {**bound_overrides(previous, script, script_hash),
                    **{key: previous[key] for key in carry if key in previous and key not in decision}}
            write_yaml(episode_folder / "audio_review.yaml", {**decision, **kept})
            write_yaml(root / "episodes/audio_review.yaml", {**decision, **kept})

        if expected_audio_hash is not None and expected_audio_hash != digest(choice.model_dump()):
            raise AppError("Audioauswahl seit der Freigabe geändert.", code="inputs_changed", status="blocked")
        # The project's music (D-189); a resume plays what its run started with, and its montage refuses a changed file.
        music = request.get("music") if resume else music_record(root)
        if expected_music_hash is not None and expected_music_hash != music_hash(music):
            raise AppError("Musik seit der Freigabe geändert.", code="inputs_changed", status="blocked")
        # From here on the choice as this project's language speaks it; the recording binds only that (D-147).
        choice = choice.for_language(config.language)
        script_manifest, script, script_hash = reviewed_episode(root, config, episode)
        config_hash = project_hash(config)
        if ((expected_script_hash is not None and expected_script_hash != script_hash) or
                (expected_readable_hash is not None and expected_readable_hash != file_hash(root / "episodes" / episode / "script.md")) or
                (expected_config_hash is not None and not approves_brief(expected_config_hash, config))):
            raise AppError("Skript oder Stimmen seit der Freigabe geändert. Bitte erneut prüfen.", code="script_edited", status="blocked")
        if expected_expression_hash is not None and expected_expression_hash != reading_hash(
                root, episode, script_hash, backchannels=bool(backchannels_for(choice, config.language))):
            # The approval covers the tags the reader saw; tags placed anew afterwards need a new reading.
            raise AppError("Der Ausdruck wurde seit dem Lesen neu gesetzt. Bitte das Skript mit den aktuellen Tags lesen "
                           "und erneut freigeben.", code="script_edited", status="blocked")
        table = load_forms(root)
        decision_now = read_yaml(episode_folder / "audio_review.yaml") if (episode_folder / "audio_review.yaml").is_file() else {}
        overrides, stale_forms = fitting_overrides(decision_now, script, script_hash)
        # What the engines and the expression layer hear: the operator's forms, and <, > and | said as words.
        spoken_overrides = symbol_overrides(script, table, overrides, config.language)
        engine = worker_path()
        inputs = {"version": "episode_audio.v1", "project": config_hash, "episode_id": episode,
                  "script_run_id": script_manifest.run_id, "script_sha256": script_hash,
                  "script": script.model_dump(), "worker_sha256": engine_hashes(engine)[0]}
        if table.entries or overrides:
            # Only a project that uses spoken forms binds them, so existing runs keep their hash.
            inputs["spoken_forms"] = {"table": table.model_dump(), "overrides": overrides}
        if audio_choice is not None:
            inputs["audio_generation"] = audio_generation_record(choice)
        if music:
            # Only a project with music binds it, so every other recording keeps its hash.
            inputs["music"] = music
        if keep_recorded_tags:
            # Kept for a resume; only the bulk approval sets it.
            inputs["keep_recorded_tags"] = True
        google = choice.provider == "google_gemini_tts"
        eleven = choice.provider == ELEVENLABS_PROVIDER
        passages = google or eleven
        if choice.remote:
            inputs["speech_model"] = choice.model
            inputs["speech_version"] = (GOOGLE_SPEECH_VERSION if google else ELEVENLABS_SPEECH_VERSION if eleven
                                        else SPEECH_VERSION)
            # The engine's own file: a Google recording binds google_speech.py, an ElevenLabs one elevenlabs_speech.py,
            # an OpenRouter one speech.py.
            # Hashed as text with LF line ends (engine_hashes), the same in every checkout and in the wheel.
            engine = Path(__file__).with_name("google_speech.py" if google else "elevenlabs_speech.py" if eleven
                                              else "speech.py")
            inputs["worker_sha256"] = engine_hashes(engine)[0]
            if passages:
                # A Google script in which a third host speaks binds the speaker bound too (google_speech.passage_rule);
                # ElevenLabs speaks every host of a passage in one request and keeps its rule.
                inputs["passages"] = passage_rule(script) if google else ELEVENLABS_PASSAGE_RULE
            if choice.expression:
                inputs["expression_version"] = EXPRESSION_VERSION
        # The voices this episode is spoken in: swapped in an even-numbered one when the roles alternate, and with the
        # third host's voice when it speaks here (D-179, D-288).
        voiced = choice.for_episode(episode).for_hosts(config, {segment.speaker_id for segment in script.segments})
        audio_config = config.model_copy(update={"voice_profile": voiced.voices})
        reactions = backchannels_for(choice, config.language)
        if eleven:
            # Every passage must fit one request before anything is asked for: with the tags the reader saw, if any; the
            # synthesis checks again with the tags this run speaks.
            reading = saved_expression(root, episode, script_hash, backchannels=bool(reactions)) if choice.expression else None
            elevenlabs_fit(script, heard_texts(script, table, spoken_overrides, (reading or {}).get("segments")),
                           voiced.spoken_styles(config.language))

        def expression_tags():
            """The inline tags this run placed (expression stage), empty for a run without the layer."""
            saved = work / "expression.json"
            return json.loads(saved.read_text(encoding="utf-8"))["segments"] if saved.exists() else {}

        def validate_audio(batch, report):
            if google:
                return check_google_rows(root, batch, report, voiced, config.language, table=table,
                                         overrides=spoken_overrides, expression=expression_tags())
            if eleven:
                return check_elevenlabs_rows(root, batch, report, voiced, config.language, table=table,
                                             overrides=spoken_overrides, expression=expression_tags())
            return (check_gemini_rows(root, batch, report, voiced, config.language, table=table,
                                      overrides=spoken_overrides, expression=expression_tags())
                    if choice.remote
                    else check_rows(root, batch, report, audio_config, table=table, overrides=spoken_overrides))
        if resume:
            # Bound as the run started: its operational fields from its snapshot (storage.bound_brief, D-038), except
            # what decides a Qwen take's sound; its engine file as text or, as recordings bound it before, as bytes.
            snapshot = path.parent / "project_snapshot.yaml"
            bound = bound_brief(config, read_yaml(snapshot) if snapshot.is_file() else None)
            if not choice.remote and any(getattr(bound.runtime, key) != getattr(config.runtime, key)
                                         for key in QWEN_SOUND_FIELDS):
                bound = config
            candidates = [{**inputs, "project": project_hash(bound), "worker_sha256": worker}
                          for worker in engine_hashes(engine)]
            matched = next((candidate for candidate in candidates if digest(candidate) == manifest.input_hash), None)
            if manifest.kind != "episode_audio" or matched is None:
                raise AppError("Audioeingaben geändert; einen neuen Audiolauf starten.", code="inputs_changed", status="blocked")
            inputs = matched
            if approve_audio and not manifest.audio_approved:
                # Keep the original receipt and any completed synthesis hashes intact.
                renewed_at = datetime.now(timezone.utc)
                write_json(path.parent / "resume_approvals" / f"{renewed_at.strftime('%Y%m%d_%H%M%S_%f')}.json", {
                    "approved_at": renewed_at.isoformat(), "audio_approved": True,
                    "script_sha256": script_hash, "script_run_id": script_manifest.run_id,
                    "input_hash": manifest.input_hash, "voices": choice.voices,
                    "authorization": approval_note or "Explicit --approve-audio on resume."})
                save_decision({
                    "script_run_id": script_manifest.run_id, "audio_run_id": manifest.run_id,
                    "status": "audio_generation_approved", "audio_approved": True,
                    "scripts": {episode: script_hash},
                    "instruction": "Vertonung auf ausdrücklichen Nutzerwunsch fortsetzen; anschließend Hörprüfung."})
                manifest.audio_approved = True
        else:
            identifier = "run_" + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f") + "_" + uuid.uuid4().hex[:8]
            path = manifest_path(root, identifier)
            approved = approve_audio or saved_approval(root, episode, script_hash, inputs.get("audio_generation"), music)
            if not approved:
                raise AppError("Audio benötigt die Freigabe des aktuellen Skripts mit --approve-audio.",
                               code="audio_approval_required", status="blocked")
            stages = ("synthesis", "assembly", "publish")
            if choice.remote and choice.expression:
                stages = ("expression", *stages)
            manifest = RunManifest(run_id=identifier, kind="episode_audio", project_hash=config_hash,
                input_hash=digest(inputs), audio_approved=True,
                stages={name: StageRecord() for name in stages})
        if not manifest.audio_approved:
            raise AppError("Audio-Freigabe fehlt.", code="audio_approval_required", status="blocked")
        work = path.parent
        if not resume:
            with file_lock(root / ".pla.audio-metadata.lock", timeout=30):
                # Re-read under the short metadata lock: another episode may
                # already have migrated their shared script manifest.
                owner = RunManifest.model_validate(read_yaml(manifest_path(root, script_manifest.run_id)))
                migrate_review_ownership(root, owner)
            write_json(work / "inputs.json", inputs)
            write_json(work / "approved_script.json", script.model_dump())
            write_yaml(work / "project_snapshot.yaml", config.model_dump(mode="json"))
            write_json(work / "approval.json", {"script_sha256": script_hash,
                "script_run_id": script_manifest.run_id, "audio_approved": True,
                "authorization": approval_note or "Explicit --approve-audio or matching saved approval.",
                "voices": choice.voices, "audio_generation": inputs.get("audio_generation"),
                "editorial_quality_accepted": False})
            save_decision({
                "script_run_id": script_manifest.run_id, "audio_run_id": manifest.run_id,
                "status": "audio_generation_approved", "audio_approved": True,
                "audio_generation": inputs.get("audio_generation"), **({"music": music} if music else {}),
                "scripts": {episode: script_hash}, "instruction": "Aktuellen Text vertonen; anschließend Hörprüfung."})
        write_json(root / "runs/latest.json", {"run_id": manifest.run_id})

        def expression():
            """Inline audio tags for this recording, placed once by the script's text model and reused on a resume.
            Only tags are added; the check in expression.py keeps every word as it would be spoken anyway.

            Which tags: the ones the reader saw and approved (the reading), also where the recording differs from the
            latest one only in the montage (until 2026-12-23 such a recording spoke the old tags although the approval
            named the reading); without a reading the tags the latest recording of this script spoke; only then the text
            model. The bulk approval „mit Musik neu zusammensetzen“
            (keep_recorded_tags) shows no reading: there a recording that differs only in what the montage adds (the
            music, the tempo, the AI marking; montage_only) speaks the latest recording's tags, so every take comes
            from the cache as its card promises. A segment whose spoken form changed since goes without its tag."""
            spoken = {s.segment_id: spoken_text(s, table, spoken_overrides) for s in script.segments}
            saved = saved_expression(root, episode, script_hash, backchannels=bool(reactions))
            mark = {"backchannels": True} if reactions else {}

            def keep(tags):
                return {key: text for key, text in tags.items()
                        if key in spoken and untagged(text) == " ".join(spoken[key].split())}

            def placed(tags, source, extra=None):
                write_json(work / "expression.json", {"version": EXPRESSION_VERSION, "script_sha256": script_hash,
                                                      "segments": keep(tags), "source": source, **mark, **(extra or {})})
                return [work / "expression.json"]
            recorded = recorded_tags(root, episode, script_hash, backchannels=bool(reactions))
            if ((keep_recorded_tags or saved is None)
                    and recorded is not None and (recorded["tags"] is not None or not recorded["layer"])
                    and montage_only(root, recorded["report"], choice, voiced.voices, music, config.language)):
                # A recording without the layer spoke no tags, and the remix speaks none either.
                return placed(recorded["tags"] or {}, "recording", {"recording_run_id": recorded["run_id"]})
            if saved is not None:
                return placed(saved["segments"], "reading",
                              {"rejected": saved["rejected"]} if saved.get("rejected") else None)
            if recorded is not None and recorded["tags"] is not None:
                return placed(recorded["tags"], "recording", {"recording_run_id": recorded["run_id"]})
            pool = AdapterPool(config.runtime, script_text_generation(root, config, script_manifest.run_id), api_key=api_key)
            limits = ResearchLimits(model_calls=MAX_REJECTIONS + 1, search_rounds=1, sources=1,
                                    cost_usd=config.research_limits.cost_usd)
            write_json(work / "progress.json", {"status": "expression", "total_segments": len(script.segments)})
            tags, rejected = plan_expression(expression_invoke(pool, work, limits), script, spoken,
                                             language=config.language, labels=host_labels(config),
                                             backchannels=reactions)
            write_json(work / "expression.json", {"version": EXPRESSION_VERSION, "script_sha256": script_hash,
                                                  "segments": tags, **mark,
                                                  **({"rejected": rejected} if rejected else {})})
            return [work / "expression.json"]

        def synthesis():
            outputs, rows, unit = [], [], "passages" if passages else "segments"
            if eleven:
                # With the tags this run speaks: no passage may be over ElevenLabs' limit before the first is asked for.
                elevenlabs_fit(script, heard_texts(script, table, spoken_overrides, expression_tags()),
                               voiced.spoken_styles(config.language))
            # Segments of the finished chapters: a passage row holds several of them.
            done = 0
            for number, chapter in enumerate(script.chapters, 1):
                batch = select_script(script, [s for s in script.segments if s.chapter_id == chapter.chapter_id])
                folder = work / "synthesis" / chapter.chapter_id
                report_file, stamp_file = folder / "tts_report.json", folder / "checkpoint.json"
                signature = digest({"inputs": manifest.input_hash, "batch": batch.model_dump()})
                write_json(work / "progress.json", {"status": "synthesis", "chapter": number,
                    "chapters": len(script.chapters), "chapter_title": chapter.title,
                    "completed_segments": done, "total_segments": len(script.segments),
                    "chapter_progress": (folder / "tts_progress.json").relative_to(root).as_posix()})
                report = None
                if stamp_file.exists() and report_file.exists():
                    try:
                        stamp = json.loads(stamp_file.read_text(encoding="utf-8"))
                        if stamp == {"input_hash": signature, "sha256": file_hash(report_file)}:
                            report = json.loads(report_file.read_text(encoding="utf-8"))
                            validate_audio(batch, report)
                    except (OSError, ValueError, KeyError, AppError):
                        report = None
                if report is None:
                    if google:
                        if parallel_remote:
                            from .parallel_speech import run_parallel_google_tts
                            run_parallel_google_tts(config, batch, root, folder, voiced, speech_key,
                                                    table=table, overrides=spoken_overrides, expression=expression_tags())
                        else:
                            run_google_tts(config, batch, root, folder, voiced, speech_key,
                                           table=table, overrides=spoken_overrides, expression=expression_tags())
                    elif eleven:
                        if parallel_remote:
                            from .parallel_speech import run_parallel_elevenlabs_tts
                            run_parallel_elevenlabs_tts(config, batch, root, folder, voiced, elevenlabs_key,
                                                        table=table, overrides=spoken_overrides, expression=expression_tags())
                        else:
                            run_elevenlabs_tts(config, batch, root, folder, voiced, elevenlabs_key,
                                               table=table, overrides=spoken_overrides, expression=expression_tags())
                    elif choice.remote:
                        if parallel_remote:
                            from .parallel_speech import run_parallel_gemini_tts
                            run_parallel_gemini_tts(config, batch, root, folder, voiced, api_key,
                                                    table=table, overrides=spoken_overrides, expression=expression_tags())
                        else:
                            run_gemini_tts(config, batch, root, folder, voiced, api_key,
                                           table=table, overrides=spoken_overrides, expression=expression_tags())
                    else:
                        run_tts(audio_config, batch, root, folder, table=table, overrides=spoken_overrides)
                    report = json.loads(report_file.read_text(encoding="utf-8"))
                    validate_audio(batch, report)
                    write_json(stamp_file, {"input_hash": signature, "sha256": file_hash(report_file)})
                # A Google recording reports passages of several segments, the others one row per segment.
                rows.extend(report[unit])
                done += len(batch.segments)
                outputs.extend([report_file, stamp_file])
            report = {unit: rows, "script_sha256": script_hash, "voices": voiced.voices}
            paths = validate_audio(script, report)
            write_json(work / "tts_report.json", report)
            return [*outputs, *paths, work / "tts_report.json", work / "inputs.json",
                    work / "approved_script.json", work / "approval.json", work / "project_snapshot.yaml"]

        def assembly():
            if file_hash(root / "episodes" / episode / "script.yaml") != script_hash:
                raise AppError("Skript während der Vertonung geändert; Montage wartet auf Textprüfung.", code="script_edited", status="blocked")
            report = json.loads((work / "tts_report.json").read_text(encoding="utf-8"))
            paths = validate_audio(script, report)
            destination = root / "exports" / episode / manifest.run_id
            # Segments whose recording carries a pause tag: assembly shortens their dead air (audio.assemble).
            paused = {key for key, text in expression_tags().items() if any(tag in text for tag in PAUSE_TAGS)}

            def assembly_progress(step, done=0, total=0):
                # The Studio shows the montage step instead of a finished synthesis counter.
                write_json(work / "progress.json", {"status": "assembly", "step": step,
                                                    "completed_segments": done, "total_segments": total})
            # One episode is one MP3, whatever its length (the user's rule, 2026-10-04). Until then an episode over 30
            # minutes (max_episode_minutes) was split into parts of at most 30 minutes; the script check alone bounds
            # an episode now, at script_models.MAX_EPISODE_MINUTES. parts.json keeps its form, with the one part.
            whole = select_script(script, list(script.segments), title=script.title)
            outputs = assemble(whole, paths, destination, language=config.language, labels=host_labels(config),
                               pauses=choice.pauses, progress=assembly_progress, trim_pauses=paused, clean_ends=eleven,
                               units=passage_units(report) if passages else None,
                               tempo=choice.pace_for(config.language).tempo,
                               music=montage_music(root, music) if music else None, scratch=work)
            audio_report = json.loads((destination / "audio_report.json").read_text(encoding="utf-8"))
            parts = [{"part": 1, "audio": (destination / "audio.mp3").relative_to(root).as_posix(),
                      "duration_seconds": audio_report["duration_seconds"],
                      "segment_ids": [s.segment_id for s in whole.segments]}]
            write_json(work / "parts.json", {"parts": parts, "total_seconds": parts[0]["duration_seconds"]})
            return [*outputs, work / "parts.json"]

        def publish():
            parts = json.loads((work / "parts.json").read_text(encoding="utf-8"))
            destination = root / "exports" / episode / manifest.run_id
            labels = host_labels(config)
            # The export's texts are in the podcast's content language, never the Studio's (D-153).
            recordings = [((root / part["audio"]).relative_to(destination).as_posix(), part["duration_seconds"])
                          for part in parts["parts"]]
            atomic_text(destination / "README.md", render_export_readme(script, recordings, voiced.voices, labels,
                                                                        overrides, language=config.language))
            atomic_text(destination / "playlist.m3u", "\n".join(["#EXTM3U", *(path for path, _ in recordings)]) + "\n")
            chapters = episode_chapters(root, destination, parts)
            atomic_text(destination / "show_notes.md", render_export_notes(script, chapters, voiced, overrides, labels,
                                                                           language=config.language, music=music))
            atomic_text(destination / "listening_sheet.md", render_listening_sheet(script, chapters,
                                                                                   language=config.language))
            pronunciation = pronunciation_report(script, table, language=config.language, overrides=overrides)
            write_json(work / "pronunciation.json", pronunciation)
            report = {"run_id": manifest.run_id, "script_run_id": script_manifest.run_id,
                "script_sha256": script_hash, "voices": voiced.voices, "audio_generation": choice.model_dump(),
                "audio_generated": True, "audio_approved": True, "human_listening_reviewed": False,
                "pronunciation": pronunciation, "spoken_overrides": overrides, "chapters": chapters,
                **({"stale_spoken_overrides": stale_forms} if stale_forms else {}),
                **({"speech_usage": run_usage(work), "takes_credits": takes_credits(root, json.loads(
                    (work / "tts_report.json").read_text(encoding="utf-8")).get("passages"))} if choice.remote else {}),
                **({"music": music} if music else {}),
                "status": "awaiting_listening_review", **parts}
            write_json(root / "reports" / f"{episode}_audio.json", report)
            write_json(root / "episodes" / episode / "audio_latest.json", report)
            save_decision({"script_run_id": script_manifest.run_id,
                "audio_run_id": manifest.run_id, "status": "awaiting_listening_review", "audio_approved": True,
                "audio_generation": inputs.get("audio_generation"), **({"music": music} if music else {}),
                "scripts": {episode: script_hash}, "human_listening_reviewed": False})
            write_json(work / "progress.json", {"status": "completed", "segments": len(script.segments)})
            return [destination / "README.md", destination / "playlist.m3u",
                    destination / "show_notes.md", destination / "listening_sheet.md",
                    work / "pronunciation.json",
                    root / "reports" / f"{episode}_audio.json", root / "episodes" / episode / "audio_latest.json"]

        return execute_stages(root, manifest, path, {"expression": expression, "synthesis": synthesis,
                                                     "assembly": assembly, "publish": publish})
