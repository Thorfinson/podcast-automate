"""What the three API speech routes share about one take: how often it is asked for, whether it can be what was asked,
which segments an error belongs to, and what was billed.

It stands apart from the engines (speech, google_speech, elevenlabs_speech) because every recording binds the text of
its engine's file (episode_audio's worker_sha256): a change here never stops a waiting recording.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from http.client import IncompleteRead
from pathlib import Path

from .errors import AppError
from .storage import read_optional_json, write_json

# A take of 80 characters or more is spoken at 8 to 25 characters per second (speech.take_defect, 2026-10-02).
HEALTH_MIN_CHARACTERS = 80
HEALTH_RATE = (8.0, 25.0)
# A digit is written as one character and spoken as up to about eight („283“ is „zweihundertdreiundachtzig“). Without
# it a turn that lists years looked half as fast as it was: of the 10,534 ElevenLabs turns of 80 characters or more
# measured on 2026-12-23, the only two under 8 characters per second were such lists, and with their digits counted as
# spoken no turn was under 10.
SPOKEN_CHARACTERS_PER_DIGIT = 8
# One passage is asked for at most twice in a run: once more after an answer without audio or an implausible take.
TAKES_PER_PASSAGE = 2
BRACKET_TAG = re.compile(r"\[[^\[\]]*\]")
# The errors that belong to the passage they arose in, so their message opens with its segments. A key, a quota or a
# connection has nothing to do with the passage; those carry the segments in their details only.
PASSAGE_CODES = {"invalid_speech", "invalid_audio", "speech_refused", "credential_in_prompt", "google_speech_request",
                 "elevenlabs_speech_request", "openrouter_speech_request"}
USAGE_FILE = "speech_usage.json"


class NoAudio(AppError):
    """The provider answered, but without audio: a refused passage, or text instead of speech. ``reason`` is what it
    said, already without credentials."""

    def __init__(self, message, reason=""):
        super().__init__(message, code="invalid_audio", status="blocked",
                         details={"provider_message": reason} if reason else None)


def whole_answer(raw, headers, limit):
    """``raw`` if it is the whole answer; a transfer cut before its declared length is raised as the connection error
    it is, so the engine asks again. ``http.client`` returns the short data without an error when it is read with a
    size (2026-12-23). Data over ``limit`` was cut by the reader and is refused by the engine."""
    declared = str(headers.get("Content-Length") or "") if headers else ""
    if declared.isdigit() and len(raw) < min(int(declared), limit + 1):
        raise IncompleteRead(b"", int(declared) - len(raw))
    return raw


def rate_defect(text, seconds):
    """Why ``text`` cannot have been spoken in ``seconds``; empty if plausible or too short to tell. Too slow is
    judged with the digits counted as spoken, too fast by the characters as written, so numbers never raise either."""
    characters = len(" ".join(text.split()))
    if characters < HEALTH_MIN_CHARACTERS or seconds <= 0:
        return ""
    spoken = characters + (SPOKEN_CHARACTERS_PER_DIGIT - 1) * sum(letter.isdigit() for letter in text)
    slowest, fastest = HEALTH_RATE
    if spoken / seconds >= slowest and characters / seconds <= fastest:
        return ""
    return (f"{characters} Zeichen in {seconds:.2f} s Audio, also {characters / seconds:.1f} Zeichen pro Sekunde; "
            f"plausibel sind {slowest:g} bis {fastest:g}.")


def turn_defect(voice_segments, turns):
    """Why one turn of a passage cannot be what was asked, by the times ElevenLabs returns for every turn
    (``dialogue_input_index``); empty if plausible, or without times. The rate of the whole passage hides one turn that
    is cut or runs twice: at the usual 16 characters per second a passage loses a third of its text unnoticed."""
    seconds = {}
    for row in voice_segments or []:
        try:
            seconds[row["dialogue_input_index"]] = (seconds.get(row["dialogue_input_index"], 0.0)
                                                    + float(row["end_time_seconds"]) - float(row["start_time_seconds"]))
        except (KeyError, TypeError, ValueError):
            return ""
    for index, (_, text) in enumerate(turns if seconds else ()):
        said = BRACKET_TAG.sub(" ", text)
        if index not in seconds and len(" ".join(said.split())) >= HEALTH_MIN_CHARACTERS:
            return f"Redebeitrag {index + 1} von {len(turns)} fehlt in der Aufnahme."
        if defect := rate_defect(said, seconds.get(index, 0.0)):
            return f"Redebeitrag {index + 1} von {len(turns)}: {defect}"
    return ""


class SpeechUsage:
    """The answers a speech provider gave, and so billed, for one chapter of a recording. Kept in the chapter's run
    folder and written at once, so a stopped and resumed recording still counts what it paid for; without a path (a
    voice sample) only in memory."""

    def __init__(self, path=None):
        self.path = Path(path) if path else None
        rows = read_optional_json(self.path, []) if self.path else []
        self.rows = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []

    def save(self):
        if self.path:
            write_json(self.path, self.rows)

    def answered(self, characters, credits=None):
        """A 200 for a request of ``characters``; nothing is known of the audio yet."""
        self.rows.append({"at": datetime.now(timezone.utc).isoformat(), "characters": characters,
                          "credits": number(credits), "seconds": None, "accepted": False})
        self.save()

    def judged(self, seconds, accepted):
        """The audio of the latest answer and whether the recording keeps it."""
        if self.rows:
            self.rows[-1].update(seconds=round(seconds, 2), accepted=accepted)
            self.save()


def number(value):
    """A provider's count („416“) as a number; None for anything else."""
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return None
    return int(amount) if amount.is_integer() else amount if amount == amount and abs(amount) != float("inf") else None


def usage_sum(rows):
    """The usage of a recording's rows (SpeechUsage): every billed answer, ``refused`` those it did not keep.
    ``credits`` is None where no answer named any (only ElevenLabs does)."""
    credits = [row["credits"] for row in rows if isinstance(row.get("credits"), (int, float))]
    return {"requests": len(rows), "refused": sum(not row.get("accepted") for row in rows),
            "characters": sum(row.get("characters") or 0 for row in rows),
            "seconds": round(sum(row.get("seconds") or 0 for row in rows), 1),
            "credits": sum(credits) if credits else None}


def run_usage(work):
    """What the recording run in ``work`` was billed, over its chapters and resumes; zero requests when every take
    came from the cache."""
    rows = []
    for path in sorted((Path(work) / "synthesis").glob("*/" + USAGE_FILE)):
        rows.extend(SpeechUsage(path).rows)
    return usage_sum(rows)


def takes_credits(root, rows):
    """The credits of the takes a recording is made of (the passages of its tts_report.json), from their cache
    records, whenever they were made; None where no take names any."""
    total = None
    for row in rows or []:
        try:
            path = Path(root) / "cache/audio" / row["path"]
        except (KeyError, TypeError):
            continue
        record = read_optional_json(path.with_suffix(".json"), {})
        amount = number(record.get("credits")) if isinstance(record, dict) else None
        if amount is not None:
            total = (total or 0) + amount
    return total


def recording_view(root, report):
    """What the Studio shows of a recording's speech: ``speech_usage`` (usage_sum) as the recording stored it, None for
    one made before 2026-12-23, and ``takes_credits``, also for an older one. ``report`` is the episode's
    audio_latest.json or reports/<episode>_audio.json; anything missing is None, never an error."""
    report = report if isinstance(report, dict) else {}
    usage = report.get("speech_usage")
    credits = report.get("takes_credits")
    if credits is None and isinstance(report.get("run_id"), str) and re.fullmatch(r"[\w-]+", report["run_id"]):
        saved = read_optional_json(Path(root) / "runs" / report["run_id"] / "tts_report.json", {})
        credits = takes_credits(root, saved.get("passages") if isinstance(saved, dict) else None)
    return {"speech_usage": usage if isinstance(usage, dict) else None, "takes_credits": credits}


def checked_take(ask, defect, usage, service, kept):
    """One passage's take: ``ask()`` returns its PCM and record, ``defect(pcm, record)`` why it cannot be what was
    asked. An answer without audio or an implausible take is asked for once more (TAKES_PER_PASSAGE), then the
    recording stops: as ``speech_refused`` when no answer had audio, which another resume would only meet again, else
    as ``invalid_speech``. ``service`` names the provider and ``kept`` ends the message."""
    problems = []
    for _ in range(TAKES_PER_PASSAGE):
        try:
            pcm, record = ask()
        except NoAudio as exc:
            problems.append(exc)
            continue
        found = defect(pcm, record)
        usage.judged(len(pcm) / 48000, not found)
        if not found:
            return pcm, record
        problems.append(found)
    if all(isinstance(problem, NoAudio) for problem in problems):
        reason = problems[-1].details.get("provider_message") or problems[0].details.get("provider_message") or ""
        raise AppError(f"{service} lieferte zweimal kein Audio" + (f": {reason.rstrip(' .')}" if reason else "") + ". Den Abschnitt "
                       "umformulieren oder ihm eine andere Sprechform geben, dann neu vertonen; fertige Aufnahmen "
                       "bleiben gespeichert.", code="speech_refused", status="blocked",
                       details={"provider_message": reason} if reason else None)
    raise AppError(f"{service} lieferte zweimal eine unplausible Aufnahme. Zuerst: {problems[0]} Dann: {problems[1]} "
                   + kept, code="invalid_speech", status="blocked")


def in_passage(exc, segment_ids, word="Abschnitt"):
    """``exc`` with the segments it arose at in its details, and in its message where it is about them
    (PASSAGE_CODES), so the listener knows which stretch to check."""
    span = segment_ids[0] + (f" bis {segment_ids[-1]}" if len(segment_ids) > 1 else "")
    message = f"{word} {span}: {exc}" if exc.code in PASSAGE_CODES else str(exc)
    return AppError(message, code=exc.code, status=exc.status, details={
        **exc.details, "segment_ids": list(segment_ids), **({"segment_id": segment_ids[0]} if len(segment_ids) == 1 else {})})


def said_instead(data):
    """What an answer without audio says, as short text for refusal_reason: its error, its status and the text parts
    in place of speech."""
    if not isinstance(data, dict):
        return ""
    parts = []
    error = data.get("error")
    if isinstance(error, dict) and error.get("message"):
        parts.append(str(error["message"]))
    for key in ("finish_reason", "status"):
        if isinstance(data.get(key), str) and data[key] != "completed":
            parts.append(data[key])
    for step in data.get("steps") or []:
        for item in (step.get("content") or []) if isinstance(step, dict) else []:
            if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip():
                parts.append(item["text"])
    return json.dumps({"error": {"message": " · ".join(parts)}}) if parts else ""
